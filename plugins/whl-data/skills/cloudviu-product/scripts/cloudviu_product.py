#!/usr/bin/env python3
"""
cloudviu-product : product master ของ CloudViu - ค้นหา / สร้าง / แก้ไข / ลบ สินค้าทีละตัว
ใช้ login / บัญชีของ cloudviu-connector (โฟลเดอร์ข้างกัน)

  python cloudviu_product.py --account <บัญชี> --org <project> product-list   [--find <คำ>]
  python cloudviu_product.py --account <บัญชี> --org <project> product-show   --sku <sku>
  python cloudviu_product.py --account <บัญชี> --org <project> product-refs   [--brand <คำ>]
  python cloudviu_product.py --account <บัญชี> --org <project> product-create --sku --name --brand-id --category-ids ... [ช่องอื่น] [--yes]
  python cloudviu_product.py --account <บัญชี> --org <project> product-edit   --sku <sku> [ช่องที่จะแก้] [--yes]
  python cloudviu_product.py --account <บัญชี> --org <project> product-delete --sku <sku> [--yes]

ทดสอบจริง (11 ธ.ค. 2026 บนโปรเจกต์ทดสอบ ด้วย SKU ทดสอบแล้วลบทิ้ง):
- สร้าง POST /products/new.data, แก้ POST /products/<id>/edit.data (ส่งทั้งตัว), ลบ DELETE /products/<id>/edit.data
- สำเร็จ = HTTP 202 + redirect แต่สคริปต์ตัดสินจากการอ่านกลับเสมอ
dry-run เป็นค่าเริ่มต้น ต้องใส่ --yes ถึงจะเขียนจริง / log ที่ ~/.cloudviu/logs/product_log.csv
ลบ: ไม่ยอมลบ SKU ที่ยังอยู่ในฟอร์มใด (คำตอบเก่าจะไม่มีสินค้าผูก) - ทางที่ปลอดภัยกว่าคือ product-edit --status inactive
หมายเหตุ: เป็น API ภายในของ CloudViu ไม่ใช่ API ทางการ อาจเปลี่ยนได้ทุกเมื่อ
"""
import argparse
import csv
import datetime as dt
import gzip
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
CONNECTOR_DIR = os.environ.get("CLOUDVIU_CONNECTOR_DIR") or os.path.abspath(os.path.join(HERE, "..", "..", "cloudviu-connector", "scripts"))
HOME = os.environ.get("CLOUDVIU_HOME") or os.path.join(os.path.expanduser("~"), ".cloudviu")
LOG_PATH = os.path.join(HOME, "logs", "product_log.csv")
# ช่องที่หน้าเว็บส่ง (ไม่รวม categoryIds / attributeIds / brandId / unitItemId / projectId ซึ่งสร้างแยก)
FIELDS = ("sku", "name", "nameEn", "type", "uom", "status", "marketPrice", "unitQty", "weight", "barcode",
          "description", "order", "label", "isCompetitor", "image")
EDITABLE = {"name": "name", "name_en": "nameEn", "type": "type", "uom": "uom", "status": "status",
            "price": "marketPrice", "unit_qty": "unitQty", "weight": "weight", "barcode": "barcode",
            "description": "description", "order": "order", "label": "label"}


def connector(account, org):
    if not os.path.isfile(os.path.join(CONNECTOR_DIR, "cloudviu.py")):
        sys.exit(f"ERROR: ไม่พบ cloudviu-connector ที่ {CONNECTOR_DIR}")
    sys.path.insert(0, CONNECTOR_DIR)
    flag = ["--project", account[8:]] if account.startswith("project:") else ["--account", account]
    saved, sys.argv = sys.argv, ["cloudviu.py", *flag, "--org", str(org)]
    try:
        import cloudviu
    finally:
        sys.argv = saved
    return cloudviu


def log(account, org, action, target, code, note):
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    new = not os.path.exists(LOG_PATH)
    with open(LOG_PATH, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "account", "org", "action", "target", "http", "note"])
        w.writerow([dt.datetime.now().isoformat(timespec="seconds"), account, org, action, target, code, note])


def send(c, s, method, path, fields):
    body = urllib.parse.urlencode(fields).encode() if fields is not None else b""
    req = urllib.request.Request(c.BASE + path, data=body, method=method)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        r = s.opener.open(req, timeout=60)
        code, h, raw = r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        code, h, raw = e.code, e.headers, e.read()
    if h.get("Content-Encoding") == "gzip":
        raw = gzip.decompress(raw)
    text = raw.decode("utf-8", "replace")
    try:
        rep = json.dumps(c.decode_turbo(text), ensure_ascii=False, default=str)[:200]
    except ValueError:
        rep = text[:200]
    return code, rep


# ------------------------------------------------------------------ reads
def all_products(c, s):
    d = c.fetch_json(s, "/product-form-search", "routes/_resource.product-form-search", {})
    items = d.get("products") or []
    return items.get("items") if isinstance(items, dict) else items


def by_sku(c, s, sku):
    hits = [p for p in all_products(c, s) if p.get("sku") == sku]
    if len(hits) > 1:
        c.die(f"SKU {sku} ซ้ำ {len(hits)} ตัว (id {[p.get('id') for p in hits]}) - แก้ในหน้าเว็บ")
    return hits[0] if hits else None


def one(c, s, pid):
    d = c.decode_turbo(s.get(f"{c.BASE}/products/{pid}.data")[2])
    p = ((d.get("routes/_app.products.$id") or {}).get("data") or {}).get("product")
    if not p or p.get("id") != pid:
        c.die(f"อ่านสินค้า id {pid} ไม่ได้")
    return p


def categories(c, s):
    d = c.fetch_json(s, "/product-categories", "routes/_app.product-categories._index", {"page": 1, "limit": 500})
    return {x["id"]: x for x in d.get("productCategories") or []}


def brands(c, s):
    out, page = {}, 1
    while True:
        d = c.fetch_json(s, "/brands", "routes/_app.brands._index", {"page": page, "limit": 100})
        blk = d.get("data") or {}
        for b in blk.get("items") or []:
            out[b["id"]] = b
        if page >= int((blk.get("meta") or {}).get("totalPages") or 1):
            return out
        page += 1


def forms_using(c, s, sku):
    """[(campaignId, formId, form name, question)] ที่มี SKU นี้"""
    hits = []
    camps = c.fetch_json(s, "/campaigns", "routes/_app.campaigns._index", {"page": 1, "limit": 500}).get("campaigns") or []
    if isinstance(camps, dict):
        camps = camps.get("items") or []
    for cp in camps:
        d = c.fetch_json(s, f"/campaigns/{cp['id']}", "routes/_app.campaigns.$id", {})
        camp = d.get("data") if isinstance(d.get("data"), dict) else d
        for f in camp.get("forms") or []:
            for it in f.get("items") or []:
                skus = {x.get("sku") for key in ("data", "products") for x in (it.get(key) or []) if isinstance(x, dict)}
                skus |= {x.get("sku") for x in (it.get("option") or {}).get("data") or [] if isinstance(x, dict)}
                if sku in skus:
                    hits.append((cp["id"], f["id"], f.get("name"), it.get("label")))
    return hits


def payload_of(p, project_id):
    body = {k: p.get(k) for k in FIELDS}
    body.update({"brandId": p.get("brandId"), "unitItemId": p.get("unitItemId"),
                 "categoryIds": [x["id"] for x in p.get("categories") or []],
                 "attributeIds": [x["id"] for x in p.get("attributes") or []], "projectId": project_id})
    return body


def short(p):
    return (f"id {p.get('id')} | {p.get('sku')} | {p.get('name')} | {p.get('status')} | type {p.get('type')} | brand {p.get('brandId')} | "
            f"category {[x.get('id') for x in p.get('categories') or []]} | ราคา {p.get('marketPrice')} | uom {p.get('uom')}")


def cmd_list(c, s, a):
    ps = all_products(c, s)
    if a.find:
        q = a.find.lower()
        ps = [p for p in ps if q in str(p.get("sku", "")).lower() or q in str(p.get("name", "")).lower()]
    print(f"โปรเจกต์ {c.PROJECT_ID}: {len(ps)} สินค้า{' ที่ตรงกับ ' + a.find if a.find else ''}")
    for p in ps[:a.limit]:
        print(f"  id {p.get('id')} | {p.get('sku')} | {p.get('name')} | {p.get('status')}")
    if len(ps) > a.limit:
        print(f"  ... อีก {len(ps) - a.limit} (ใช้ --find หรือ --limit)")


def cmd_show(c, s, a):
    p = by_sku(c, s, a.sku)
    if not p:
        c.die(f"ไม่พบ SKU {a.sku}")
    print(short(one(c, s, p["id"])))


def cmd_refs(c, s, a):
    cats = categories(c, s)
    print(f"category ของโปรเจกต์ {c.PROJECT_ID}:")
    for x in cats.values():
        print(f"  {x['id']} | {x.get('name')} | {x.get('value')}")
    if not a.brand:
        print("brand: ใช้ --brand <คำ> เพื่อค้น (รายการ brand เป็นรายการกลางของทุกลูกค้า) หรือดู brand ของสินค้าเดิมด้วย product-show")
        return
    bs = brands(c, s)
    if a.brand:
        q = a.brand.lower()
        print(f"ค้นหา brand '{a.brand}' (รายการกลางทุกลูกค้า - เลือกให้ถูกเจ้า):")
        for b in bs.values():
            if q in str(b.get("name", "")).lower() or q in str(b.get("value", "")).lower():
                print(f"  {b['id']} | {b.get('name')} | {b.get('value')} | client {b.get('clientId')}")


# ------------------------------------------------------------------ writes
def check_refs(c, s, brand_id, cat_ids):
    cats = categories(c, s)
    bad = [x for x in cat_ids if x not in cats]
    if bad:
        c.die(f"category {bad} ไม่อยู่ในโปรเจกต์นี้ - ดูด้วย product-refs")
    if brand_id not in brands(c, s):
        c.die(f"ไม่พบ brand {brand_id} - ดูด้วย product-refs --brand <คำ>")


def cmd_create(c, s, a):
    if by_sku(c, s, a.sku):
        c.die(f"SKU {a.sku} มีอยู่แล้ว - ไม่สร้างซ้ำ (แก้ด้วย product-edit)")
    check_refs(c, s, a.brand_id, a.category_ids)
    body = {"sku": a.sku, "name": a.name, "nameEn": a.name_en or "", "type": a.type, "uom": a.uom or "",
            "status": a.status or "active", "marketPrice": a.price or 0, "unitQty": a.unit_qty or 0,
            "weight": a.weight or "", "barcode": a.barcode or "", "description": a.description or "",
            "order": a.order, "label": a.label or "", "isCompetitor": bool(a.competitor), "image": None,
            "brandId": a.brand_id, "categoryIds": a.category_ids, "attributeIds": [], "unitItemId": None,
            "projectId": c.PROJECT_ID}
    print("จะสร้าง:", json.dumps({k: v for k, v in body.items() if v not in ("", None, [])}, ensure_ascii=False))
    if not a.yes:
        print("dry-run (ยังไม่ได้เขียนอะไร) - ตรวจแล้วใส่ --yes เพื่อทำจริง")
        return
    n0 = len(all_products(c, s))
    code, rep = send(c, s, "POST", "/products/new.data", {"data": json.dumps(body, ensure_ascii=False)})
    log(a.account, c.PROJECT_ID, "product-create", a.sku, code, rep)
    print(f"POST: HTTP {code} {rep[:120]}")
    p = by_sku(c, s, a.sku)
    n1 = len(all_products(c, s))
    if not p or n1 != n0 + 1:
        print(f"!! อ่านกลับไม่พบ SKU ใหม่ (จำนวน {n0} -> {n1}) - อย่าสั่งซ้ำก่อนเช็คในหน้าเว็บ")
        sys.exit(2)
    full = one(c, s, p["id"])
    diff = [k for k in ("name", "status", "brandId") if full.get(k) != body[k]]
    if sorted(x["id"] for x in full.get("categories") or []) != sorted(a.category_ids):
        diff.append("categoryIds")
    print("อ่านกลับ:", short(full))
    if diff:
        print(f"!! ช่องไม่ตรง: {diff}")
        sys.exit(2)
    print(f"สร้างแล้ว - จำนวนสินค้า {n0} -> {n1}")


def cmd_edit(c, s, a):
    p0 = by_sku(c, s, a.sku)
    if not p0:
        c.die(f"ไม่พบ SKU {a.sku}")
    p = one(c, s, p0["id"])
    body = payload_of(p, c.PROJECT_ID)
    changes = {}
    for opt, key in EDITABLE.items():
        v = getattr(a, opt)
        if v is not None and v != body.get(key):
            changes[key] = (body.get(key), v)
            body[key] = v
    if a.brand_id is not None and a.brand_id != body["brandId"]:
        changes["brandId"] = (body["brandId"], a.brand_id)
        body["brandId"] = a.brand_id
    if a.category_ids is not None and sorted(a.category_ids) != sorted(body["categoryIds"]):
        changes["categoryIds"] = (body["categoryIds"], a.category_ids)
        body["categoryIds"] = a.category_ids
    if "brandId" in changes or "categoryIds" in changes:
        check_refs(c, s, body["brandId"], body["categoryIds"])
    print("ตอนนี้:", short(p))
    if not changes:
        print("ไม่มีอะไรต้องเปลี่ยน")
        return
    for k, (old, new) in changes.items():
        print(f"  ~ {k}: {old!r} -> {new!r}")
    print("  ช่องอื่นส่งกลับเหมือนเดิมทุกช่อง (ระบบรับทั้งตัว)")
    if not a.yes:
        print("dry-run (ยังไม่ได้เขียนอะไร) - ตรวจแล้วใส่ --yes เพื่อทำจริง")
        return
    code, rep = send(c, s, "POST", f"/products/{p['id']}/edit.data", {"data": json.dumps(body, ensure_ascii=False)})
    log(a.account, c.PROJECT_ID, "product-edit", f"{a.sku} {list(changes)}", code, rep)
    print(f"POST: HTTP {code} {rep[:120]}")
    after = payload_of(one(c, s, p["id"]), c.PROJECT_ID)
    bad = [k for k in body if k not in ("image",) and
           (sorted(after.get(k)) if isinstance(after.get(k), list) else after.get(k)) !=
           (sorted(body[k]) if isinstance(body[k], list) else body[k])]
    print("อ่านกลับ:", short(one(c, s, p["id"])))
    if bad:
        print(f"!! ช่องไม่ตรงกับที่ส่ง: {bad}")
        sys.exit(2)
    print("แก้แล้ว - ตรงกับที่ตั้งใจ")


def cmd_delete(c, s, a):
    p = by_sku(c, s, a.sku)
    if not p:
        c.die(f"ไม่พบ SKU {a.sku}")
    print("จะลบ:", short(one(c, s, p["id"])))
    used = forms_using(c, s, a.sku)
    if used:
        print(f"!! SKU นี้ยังอยู่ในฟอร์ม {len(used)} คำถาม:")
        for cid, fid, fn, q in used[:20]:
            print(f"   campaign {cid} form {fid} {fn} | {q}")
        c.die("ไม่ลบ - เอาออกจากฟอร์มก่อน หรือใช้ product-edit --status inactive แทน")
    print("ไม่พบในฟอร์มใดของโปรเจกต์นี้ | ลบแล้วย้อนกลับไม่ได้")
    if not a.yes:
        print("dry-run (ยังไม่ได้ลบ) - ตรวจแล้วใส่ --yes เพื่อลบจริง")
        return
    n0 = len(all_products(c, s))
    code, rep = send(c, s, "DELETE", f"/products/{p['id']}/edit.data", None)
    log(a.account, c.PROJECT_ID, "product-delete", f"{a.sku} id{p['id']}", code, rep)
    print(f"DELETE: HTTP {code} {rep[:120]}")
    left = by_sku(c, s, a.sku)
    n1 = len(all_products(c, s))
    if left or n1 != n0 - 1:
        print(f"!! อ่านกลับ: SKU ยังอยู่={bool(left)} จำนวน {n0} -> {n1}")
        sys.exit(2)
    print(f"ลบแล้ว - จำนวนสินค้า {n0} -> {n1}")


def main():
    ap = argparse.ArgumentParser(description="CloudViu product master")
    ap.add_argument("--account", help="บัญชี (~/.cloudviu/accounts/<ชื่อ>.json)")
    ap.add_argument("--project", help="บัญชีแบบเก่า (skill cloudviu-<project>)")
    ap.add_argument("--org", type=int, required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("product-list")
    p.add_argument("--find")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("product-show")
    p.add_argument("--sku", required=True)
    p.set_defaults(fn=cmd_show)
    p = sub.add_parser("product-refs", help="category ของโปรเจกต์ + brand ที่ใช้อยู่ / ค้น brand")
    p.add_argument("--brand")
    p.set_defaults(fn=cmd_refs)

    def fields(p, create):
        p.add_argument("--name", required=create)
        p.add_argument("--name-en")
        p.add_argument("--type", required=create, help="ประเภทสินค้า (ระบบบังคับตอนสร้าง)")
        p.add_argument("--uom")
        p.add_argument("--status", choices=("active", "inactive"))
        p.add_argument("--price", type=float)
        p.add_argument("--unit-qty", type=int)
        p.add_argument("--weight")
        p.add_argument("--barcode")
        p.add_argument("--description")
        p.add_argument("--order", type=int)
        p.add_argument("--label")
        p.add_argument("--brand-id", type=int, required=create)
        p.add_argument("--category-ids", type=int, nargs="+", required=create)
        p.add_argument("--yes", action="store_true")

    p = sub.add_parser("product-create")
    p.add_argument("--sku", required=True)
    p.add_argument("--competitor", action="store_true", help="สินค้าคู่แข่ง")
    fields(p, True)
    p.set_defaults(fn=cmd_create)
    p = sub.add_parser("product-edit", help="แก้เฉพาะช่องที่ใส่ ช่องอื่นคงเดิม")
    p.add_argument("--sku", required=True)
    fields(p, False)
    p.set_defaults(fn=cmd_edit)
    p = sub.add_parser("product-delete")
    p.add_argument("--sku", required=True)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_delete)
    a = ap.parse_args()
    if bool(a.account) == bool(a.project):
        ap.error("ใส่ --account หรือ --project อย่างใดอย่างหนึ่ง")
    if a.project:
        a.account = "project:" + a.project
    c = connector(a.account, a.org)
    s = c.login()
    a.fn(c, s, a)


if __name__ == "__main__":
    main()
