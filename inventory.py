import base64
from datetime import date, datetime, timedelta, timezone
from flask import Response, abort, flash, redirect, render_template, request, url_for


def today():
    return datetime.now(timezone(timedelta(hours=5))).date()  # Pakistan time


def picture(field):
    data = request.form.get(field, "")
    if data.startswith("data:image/jpeg;base64,"):
        return base64.b64decode(data.split(",", 1)[1])


def day(value, default=None):
    try:
        return date.fromisoformat(value or "")
    except ValueError:
        return default


def init(app, db, Product, Order, require_admin):
    class Bill(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        kind = db.Column(db.String(3), nullable=False)  # "in" or "out"
        day = db.Column(db.Date, nullable=False, index=True)
        party = db.Column(db.String(120), default="")
        note = db.Column(db.Text, default="")
        image = db.deferred(db.Column(db.LargeBinary))
        has_image = db.Column(db.Boolean, default=False)
        lines = db.relationship("Move", backref="bill", cascade="all, delete-orphan")

    class Move(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        bill_id = db.Column(db.ForeignKey(Bill.id), nullable=False)
        product_id = db.Column(db.ForeignKey(Product.id), nullable=False)
        qty = db.Column(db.Integer, nullable=False)
        price = db.Column(db.Integer, default=0)
        product = db.relationship(Product)

    def record(kind, lines, when=None, party="", note="", image=None):
        """lines = [(product, qty, price)]. Changes stock and saves history."""
        bill = Bill(kind=kind, day=when or today(), party=party, note=note,
                    image=image, has_image=bool(image))
        for p, qty, price in lines:
            bill.lines.append(Move(product=p, qty=qty, price=price))
        db.session.add(bill)
        return bill

    def change_stock(pid, amount):
        q = Product.query.filter(Product.id == pid, Product.stock + amount >= 0)
        return q.update({Product.stock: Product.stock + amount})

    def products():
        return Product.query.filter_by(active=True).order_by(Product.name).all()

    def page(name, **data):
        require_admin()
        return render_template("admin.html", page=name, today=today(), **data)

    @app.get("/admin")
    def admin():
        require_admin()
        return page("home", orders=Order.query.filter_by(status="pending").all())

    @app.get("/admin/stock")
    def stock():
        require_admin()
        return page("stock", products=products())

    @app.get("/admin/item/<int:pid>")
    def item(pid):
        require_admin()
        p = db.get_or_404(Product, pid)
        start, end = day(request.args.get("from")), day(request.args.get("to"))
        q = Move.query.join(Bill).filter(Move.product_id == pid)
        if start:
            q = q.filter(Bill.day >= start)
        if end:
            q = q.filter(Bill.day <= end)
        moves = q.order_by(Bill.day.desc(), Bill.id.desc()).all()
        totals = {k: (sum(m.qty for m in moves if m.bill.kind == k),
                      sum(m.qty * m.price for m in moves if m.bill.kind == k)) for k in ("in", "out")}
        return page("item", p=p, moves=moves, totals=totals, start=start, end=end)

    @app.get("/admin/records/<kind>")
    def records(kind):
        require_admin()
        if kind not in ("in", "out"):
            abort(404)
        when = day(request.args.get("day"), today())
        bills = Bill.query.filter_by(kind=kind, day=when).order_by(Bill.id.desc()).all()
        return page("records", kind=kind, when=when, bills=bills)

    @app.get("/admin/manage")
    def manage():
        require_admin()
        edit = db.session.get(Product, request.args.get("edit", 0, type=int))
        recent = Bill.query.order_by(Bill.id.desc()).limit(15).all()
        return page("manage", products=products(), edit=edit, bills=recent)

    @app.post("/admin/save")
    def save():
        require_admin()
        f = request.form
        pid = f.get("id", type=int)
        p = db.get_or_404(Product, pid) if pid else Product(version=0, stock=0)
        p.name = f["name"].strip()[:120]
        p.category = f.get("category", "").strip()[:60]
        p.price = max(0, f.get("price", 0, type=int))
        new_qty = max(0, f.get("stock", 0, type=int))
        photo = picture("photo")
        if photo:
            p.image, p.mime, p.version = photo, "image/jpeg", p.version + 1
        diff = new_qty - p.stock
        p.stock = new_qty
        db.session.add(p)
        if diff:  # every quantity change stays in the history
            record("in" if diff > 0 else "out", [(p, abs(diff), 0)],
                   party="Correction" if pid else "Opening stock")
        db.session.commit()
        flash("Saved ✅")
        return redirect(url_for("manage"))

    @app.post("/admin/delete/<int:pid>")
    def delete(pid):
        require_admin()
        db.get_or_404(Product, pid).active = False
        db.session.commit()
        flash("Deleted.")
        return redirect(url_for("manage"))

    @app.route("/admin/bill/new/<kind>", methods=["GET", "POST"])
    def new_bill(kind):
        require_admin()
        if kind not in ("in", "out"):
            abort(404)
        f = request.form
        rows = list(zip(f.getlist("item"), f.getlist("qty"), f.getlist("rate")))
        if request.method == "POST":
            lines, error = [], None
            for name, qty, rate in rows:
                name = name.strip()[:120]
                if not name:
                    continue
                qty = int(qty) if qty.isdecimal() else 0
                rate = int(rate) if rate.isdecimal() else 0
                p = Product.query.filter(Product.active, db.func.lower(Product.name) == name.lower()).first()
                if not p and kind == "in":
                    p = Product(name=name, category="", price=0, stock=0, version=0)
                    db.session.add(p)
                    db.session.flush()
                if not p or qty < 1:
                    error = f"Check the item and number: {name}"
                    break
                if not change_stock(p.id, qty if kind == "in" else -qty):
                    error = f"Not enough stock: {name}"
                    break
                lines.append((p, qty, rate))
            if lines and not error:
                bill = record(kind, lines, day(f.get("day"), today()), f.get("party", "")[:120],
                              f.get("note", ""), picture("photo"))
                db.session.commit()
                return redirect(url_for("view_bill", bid=bill.id))
            db.session.rollback()
            flash(error or "Write at least one item.")
        return page("newbill", kind=kind, rows=rows or [("", "", "")], products=products())

    @app.get("/admin/bill/<int:bid>")
    def view_bill(bid):
        require_admin()
        return page("bill", bill=db.get_or_404(Bill, bid))

    @app.get("/admin/bill/<int:bid>/photo")
    def bill_photo(bid):
        require_admin()
        bill = db.get_or_404(Bill, bid)
        if not bill.image:
            abort(404)
        return Response(bill.image, mimetype="image/jpeg")

    @app.post("/admin/bill/<int:bid>/delete")
    def delete_bill(bid):
        require_admin()
        bill = db.get_or_404(Bill, bid)
        for m in bill.lines:
            if not change_stock(m.product_id, -m.qty if bill.kind == "in" else m.qty):
                db.session.rollback()
                flash("Cannot delete: these items have already gone out.")
                return redirect(url_for("view_bill", bid=bid))
        db.session.delete(bill)
        db.session.commit()
        flash("Bill deleted and stock corrected.")
        return redirect(url_for("manage"))

    return record