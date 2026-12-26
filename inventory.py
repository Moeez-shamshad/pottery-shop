import base64
from uuid import uuid4
from datetime import date, datetime, timedelta, timezone
from sqlalchemy.exc import IntegrityError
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

    class Once(db.Model):  # each form can be saved only one time
        key = db.Column(db.String(40), primary_key=True)

    def first_time():
        db.session.add(Once(key=request.form.get("once", "")[:40] or "none"))
        try:
            db.session.flush()
            return True
        except IntegrityError:
            db.session.rollback()
            flash("This was already saved. Nothing was added twice.")
            return False

    def same_name(name):
        return Product.query.filter(Product.active, db.func.lower(Product.name) == name.lower()).first()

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
        return render_template("admin.html", once=uuid4().hex, page=name, today=today(), **data)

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
        name = " ".join(f.get("name", "").split())[:120]
        qty, price = f.get("stock", type=int), f.get("price", type=int)
        if not name or qty is None or price is None or not 0 <= qty <= 1000000 or not 1 <= price <= 10000000:
            flash("Write the name, quantity and price correctly.")
            return redirect(url_for("manage", edit=pid))
        if not first_time():
            return redirect(url_for("manage"))
        p, other = db.get_or_404(Product, pid) if pid else None, same_name(name)
        if pid and other and other.id != pid:
            db.session.rollback()
            flash(f"Another product is already named {other.name}.")
            return redirect(url_for("manage", edit=pid))
        party, message = "Correction", "Saved."
        if p:  # only apply what the person changed, so newer sales are kept
            diff = qty - f.get("was", p.stock, type=int)
        elif other:
            p, diff, party = other, qty, "Added again"
        else:
            p, diff, party = Product(version=0, stock=0), qty, "Opening stock"
        p.name, p.price = name, price
        p.category = f.get("category", "").strip()[:60] or p.category or ""
        photo = picture("photo")
        if photo:
            p.image, p.mime, p.version = photo, "image/jpeg", p.version + 1
        db.session.add(p)
        db.session.flush()
        if diff:
            if not change_stock(p.id, diff):
                db.session.rollback()
                flash("Not enough stock for this change. Open the product again.")
                return redirect(url_for("manage", edit=pid))
            record("in" if diff > 0 else "out", [(p, abs(diff), 0)], party=party)
        if party == "Added again":
            message = f"{p.name} was already there, so {qty} were added to it."
        db.session.commit()
        flash(message)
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
        rows = list(zip(f.getlist("pid"), f.getlist("qty"), f.getlist("rate")))
        if request.method == "POST":
            if not first_time():
                return redirect(url_for("records", kind=kind))
            lines, error = [], None
            for pid, qty, rate in rows:
                p = db.session.get(Product, int(pid)) if pid.isdecimal() else None
                if not p or not p.active:
                    error = "A product was removed. Open the bill again."
                    break
                if not qty.isdecimal() or not 1 <= int(qty) <= 1000000 or not (rate or "0").isdecimal() or int(rate or 0) > 10000000:
                    error = f"Write a whole number for {p.name}."
                    break
                if not change_stock(p.id, int(qty) if kind == "in" else -int(qty)):
                    error = f"Not enough stock for {p.name}."
                    break
                lines.append((p, int(qty), int(rate or 0)))
            if lines and not error:
                bill = record(kind, lines, day(f.get("day"), today()), f.get("party", "")[:120],
                              f.get("note", ""), picture("photo"))
                db.session.commit()
                return redirect(url_for("view_bill", bid=bill.id))
            db.session.rollback()
            flash(error or "Write a quantity for at least one product.")
        return page("newbill", kind=kind, rows=rows, products=products())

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
        bill = db.get_or_404(Bill, bid, with_for_update=True)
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