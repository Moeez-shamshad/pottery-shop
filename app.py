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


import inventory


@app.before_request
def csrf_protect():
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and request.form.get("csrf") != session["csrf"]:
        abort(400, "Page expired. Go back, refresh and try again.")


def require_admin():
    if not session.get("admin"):
        abort(redirect(url_for("login")))


record = inventory.init(app, db, Product, Order, require_admin)
with app.app_context():
    db.create_all()


@app.get("/")
def index():
    products = Product.query.filter(Product.active, Product.price > 0).order_by(Product.category, Product.name).all()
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
    if action == "confirm":
        record("out", [(db.session.get(Product, i["id"]), i["qty"], i["price"]) for i in o.items],
               party=o.customer, note=f"Website order #{oid}")
    db.session.commit()
    flash(f"Order #{oid} {status}. " + ", ".join(left))
    return redirect(url_for("admin"))


if __name__ == "__main__":
    app.run(debug=True)