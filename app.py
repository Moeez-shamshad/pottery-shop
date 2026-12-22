import base64, json, os, secrets
from urllib.parse import quote
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for, Response
from flask_sqlalchemy import SQLAlchemy

ON_VERCEL = bool(os.getenv("VERCEL"))
app = Flask(__name__, static_folder="public", static_url_path="")

db_url = os.getenv("DATABASE_URL", "")
if db_url:
    db_url = "postgresql+psycopg://" + db_url.split("://", 1)[1]
elif ON_VERCEL:
    raise RuntimeError("Add DATABASE_URL in Vercel environment variables")
app.config.update(
    SECRET_KEY=os.environ["SECRET_KEY"] if ON_VERCEL else "local-dev-key",
    SQLALCHEMY_DATABASE_URI=db_url or "sqlite:///store.db",
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
    MAX_CONTENT_LENGTH=4 * 1024 * 1024,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=ON_VERCEL,
)
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD") or (None if ON_VERCEL else "admin123")
WHATSAPP = os.getenv("WHATSAPP_NUMBER", "923127963664")
db = SQLAlchemy(app)


class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(60), nullable=False)
    description = db.Column(db.Text, default="")
    price = db.Column(db.Integer, nullable=False)
    stock = db.Column(db.Integer, nullable=False)
    image = db.deferred(db.Column(db.LargeBinary))
    mime = db.Column(db.String(20))
    version = db.Column(db.Integer, default=1)
    active = db.Column(db.Boolean, default=True)


class Order(db.Model):
    __tablename__ = "orders"
    id = db.Column(db.Integer, primary_key=True)
    customer = db.Column(db.String(80))
    items = db.Column(db.JSON)
    total = db.Column(db.Integer)
    status = db.Column(db.String(12), default="pending")
    created = db.Column(db.DateTime, server_default=db.func.now())


with app.app_context():
    db.create_all()


@app.before_request
def csrf_protect():
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and request.form.get("csrf") != session["csrf"]:
        abort(400, "Page expired. Go back, refresh and try again.")


def require_admin():
    if not session.get("admin"):
        abort(redirect(url_for("login")))


@app.get("/")
def index():
    products = Product.query.filter_by(active=True).order_by(Product.category, Product.name).all()
    return render_template("index.html", products=products)


@app.get("/image/<int:pid>")
def image(pid):
    p = db.get_or_404(Product, pid)
    if not p.image:
        abort(404)
    return Response(p.image, mimetype=p.mime, headers={"Cache-Control": "public, max-age=86400"})


@app.post("/order")
def order():
    try:
        cart = {int(k): int(v) for k, v in json.loads(request.form["cart"]).items()}
    except (ValueError, KeyError, AttributeError):
        abort(400)
    items = []
    for pid, qty in cart.items():
        p = db.session.get(Product, pid)
        if not p or not p.active or qty < 1 or qty > p.stock:
            flash("Stock has changed. Please check your selection.")
            return redirect(url_for("index"))
        items.append({"id": p.id, "name": p.name, "qty": qty, "price": p.price})
    if not items:
        return redirect(url_for("index"))
    name = request.form.get("customer", "").strip()[:80]
    total = sum(i["qty"] * i["price"] for i in items)
    o = Order(customer=name, items=items, total=total)
    db.session.add(o)
    db.session.commit()
    lines = [f"Assalam o Alaikum, I want to order (Order #{o.id}):"]
    lines += [f"- {i['name']} x {i['qty']} = Rs {i['qty'] * i['price']:,}" for i in items]
    lines += [f"Total: Rs {total:,}", f"Name: {name}"]
    return redirect(f"https://wa.me/{WHATSAPP}?text={quote(chr(10).join(lines))}", 303)


@app.route("/admin/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        given = request.form.get("password", "")
        if ADMIN_PASSWORD and secrets.compare_digest(given.encode(), ADMIN_PASSWORD.encode()):
            session["admin"] = True
            return redirect(url_for("admin"))
        flash("Wrong password.")
    return render_template("login.html")


@app.post("/admin/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.get("/admin")
def admin():
    require_admin()
    edit = db.session.get(Product, request.args.get("edit", 0, type=int))
    return render_template(
        "admin.html", edit=edit,
        products=Product.query.filter_by(active=True).order_by(Product.name).all(),
        orders=Order.query.order_by(Order.id.desc()).limit(50).all())


@app.post("/admin/save")
def save():
    require_admin()
    f = request.form
    pid = f.get("id", type=int)
    p = db.get_or_404(Product, pid) if pid else Product(version=0)
    p.name, p.category = f["name"].strip()[:120], f["category"].strip()[:60]
    p.description = f.get("description", "").strip()
    p.price = max(0, f.get("price", 0, type=int))
    p.stock = max(0, f.get("stock", 0, type=int))
    photo = f.get("photo", "")  # resized in the browser, sent as a data URL
    if photo.startswith("data:image/jpeg;base64,"):
        p.image = base64.b64decode(photo.split(",", 1)[1])
        p.mime, p.version = "image/jpeg", p.version + 1
    db.session.add(p)
    db.session.commit()
    flash("Product saved.")
    return redirect(url_for("admin"))


@app.post("/admin/delete/<int:pid>")
def delete(pid):
    require_admin()
    db.get_or_404(Product, pid).active = False
    db.session.commit()
    flash("Product deleted.")
    return redirect(url_for("admin"))


@app.post("/admin/order/<int:oid>/<action>")
def update_order(oid, action):
    require_admin()
    if action not in ("confirm", "cancel"):
        abort(404)
    o = db.get_or_404(Order, oid)
    status = "confirmed" if action == "confirm" else "cancelled"
    # Claim the order first, so a double click cannot reduce stock twice
    if not Order.query.filter_by(id=oid, status="pending").update({"status": status}):
        return redirect(url_for("admin"))
    left = []
    if action == "confirm":
        for i in o.items:
            ok = Product.query.filter(Product.id == i["id"], Product.stock >= i["qty"]).update(
                {Product.stock: Product.stock - i["qty"]})
            if not ok:
                db.session.rollback()
                flash(f"Not enough stock for {i['name']}.")
                return redirect(url_for("admin"))
            left.append(f"{i['name']}: {db.session.get(Product, i['id']).stock} left")
    db.session.commit()
    flash(f"Order #{oid} {status}. " + ", ".join(left))
    return redirect(url_for("admin"))


if __name__ == "__main__":
    app.run(debug=True)
