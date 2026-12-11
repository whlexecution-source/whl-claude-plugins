#!/usr/bin/env python3
"""
cloudviu-form : ดูฟอร์มของ CloudViu และเพิ่ม SKU เข้าคำถามแบบสินค้า (product-*)
ใช้ login / บัญชีของ cloudviu-connector (โฟลเดอร์ข้างกัน)

  python cloudviu_form.py --account <บัญชี> --org <project> form-list  --campaign <id>
  python cloudviu_form.py --account <บัญชี> --org <project> form-show  --campaign <id> --form <id>
  python cloudviu_form.py --account <บัญชี> --org <project> sku-check  --skus <sku>...
  python cloudviu_form.py --account <บัญชี> --org <project> sku-add    --campaign <id> --form <id> --item <itemId> --skus <sku>... [--yes]

ทดสอบจริง (11 ธ.ค. 2026 บนฟอร์มทดสอบ):
- บันทึกฟอร์ม = ส่งฟอร์มทั้งก้อน คำถามที่ไม่ได้ส่ง = ถูกลบ -> สคริปต์ส่งคำถามเดิมครบทุกข้อเสมอ
- ระบบไม่ตรวจ SKU (รับ SKU ที่ไม่มีจริงเงียบๆ) -> สคริปต์เช็คกับ product master (active) ก่อนทุกครั้ง
- SKU อยู่ 3 ที่: data, products, option.data -> แก้พร้อมกัน
dry-run เป็นค่าเริ่มต้น ต้องใส่ --yes ถึงจะเขียนจริง / log ที่ ~/.cloudviu/logs/form_log.csv
เพิ่มอย่างเดียว ไม่ลบ SKU (ลบ SKU ที่มีคนตอบแล้วทำให้คำตอบเก่าไม่มีสินค้าผูก)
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
LOG_PATH = os.path.join(HOME, "logs", "form_log.csv")
FORM_KEYS = ("id", "name", "status", "description", "dynamic", "type", "values", "metadata", "campaignId")


def is_sku_item(it):
    return str(it.get("type") or "").startswith("product-") or it.get("type") == "give-away"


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


def get_campaign(c, s, cid):
    d = c.fetch_json(s, f"/campaigns/{cid}", "routes/_app.campaigns.$id", {})
    camp = d.get("data") if isinstance(d.get("data"), dict) else d
    if not camp or camp.get("id") != cid:
        c.die(f"อ่าน campaign {cid} ไม่ได้ (ไม่มีสิทธิ์ หรือไม่อยู่ในโปรเจกต์ที่เลือก)")
    return camp


def get_form(c, s, cid, fid):
    d = c.decode_turbo(s.get(f"{c.BASE}/campaigns/{cid}/forms/{fid}.data")[2])
    f = (d.get("routes/_app.campaigns.$id_.forms.$formId") or {}).get("data") or {}
    f = f.get("data") if isinstance(f.get("data"), dict) else f
    if f.get("id") != fid or f.get("campaignId") != cid:
        c.die(f"อ่านฟอร์ม {fid} ใน campaign {cid} ไม่ได้")
    return f


def product_master(c, s):
    d = c.fetch_json(s, "/product-form-search", "routes/_resource.product-form-search", {})
    items = d.get("products") or []
    if isinstance(items, dict):
        items = items.get("items") or []
    return {p["sku"]: p for p in items if p.get("sku")}


def skus_of(it):
    return [x.get("sku") for x in (it.get("option") or {}).get("data") or it.get("products") or it.get("data") or []]


def patch_form(c, s, cid, fid, body):
    req = urllib.request.Request(f"{c.BASE}/campaigns/{cid}/forms/{fid}.data",
                                 data=urllib.parse.urlencode({"data": json.dumps(body, ensure_ascii=False)}).encode(),
                                 method="PATCH")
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


# ------------------------------------------------------------------ read
def cmd_list(c, s, a):
    camp = get_campaign(c, s, a.campaign)
    forms = camp.get("forms") or []
    print(f"campaign {camp['id']} {camp.get('name')}: {len(forms)} ฟอร์ม")
    for f in forms:
        its = f.get("items") or []
        sk = sum(1 for it in its if is_sku_item(it))
        print(f"  form {f['id']:>6} | {str(f.get('name'))[:40]:<40} | {f.get('status')} | คำถาม {len(its)} (แบบสินค้า {sk})")


def cmd_show(c, s, a):
    f = get_form(c, s, a.campaign, a.form)
    its = f.get("items") or []
    print(f"form {f['id']} {f.get('name')} ({f.get('status')}) - คำถาม {len(its)}")
    for i, it in enumerate(its, 1):
        extra = f" | SKU {len(skus_of(it))}: {', '.join(skus_of(it)[:8])}{' ...' if len(skus_of(it)) > 8 else ''}" if is_sku_item(it) else ""
        cond = " | มีเงื่อนไข" if it.get("parent") else ""
        print(f"  {i:>2}. [{it.get('type')}] {it.get('label')} | id {it.get('id')}{cond}{extra}")


def cmd_check(c, s, a):
    pm = product_master(c, s)
    print(f"product master โปรเจกต์ {c.PROJECT_ID}: {len(pm)} SKU")
    for sku in a.skus:
        p = pm.get(sku)
        st = "ไม่พบ" if not p else ("active" if str(p.get("status", "active")).lower() == "active" else f"ไม่ active ({p.get('status')})")
        print(f"  {sku}: {st}{' - ' + str(p.get('name')) if p else ''}")


# ------------------------------------------------------------------ write
def cmd_add(c, s, a):
    f = get_form(c, s, a.campaign, a.form)
    items = f.get("items") or []
    hit = [it for it in items if it.get("id") == a.item]
    if not hit:
        c.die(f"ไม่พบคำถาม id {a.item} ในฟอร์มนี้ - ดู id ด้วย form-show")
    it = hit[0]
    if not is_sku_item(it):
        c.die(f"คำถาม '{it.get('label')}' เป็นแบบ {it.get('type')} ไม่ใช่แบบสินค้า - เพิ่ม SKU ไม่ได้")
    pm = product_master(c, s)
    bad = [k for k in a.skus if k not in pm or str(pm[k].get("status", "active")).lower() != "active"]
    if bad:
        c.die(f"SKU ไม่มีใน product master หรือไม่ active: {bad} - ไม่ทำอะไร (ระบบไม่ตรวจให้ จึงต้องหยุดตรงนี้)")
    old = skus_of(it)
    todo = []
    for k in a.skus:
        if k not in old and k not in todo:
            todo.append(k)
    print(f"form {f['id']} {f.get('name')}: คำถาม [{it.get('type')}] {it.get('label')}")
    print(f"  SKU เดิม {len(old)} -> หลังทำ {len(old) + len(todo)}")
    for k in todo:
        print(f"  + {k} {pm[k].get('name') or ''}")
    skip = [k for k in a.skus if k in old]
    if skip:
        print(f"  (มีอยู่แล้ว: {skip})")
    print(f"  คำถามอื่นในฟอร์ม {len(items) - 1} ข้อ ส่งกลับเหมือนเดิมทุกข้อ")
    if not todo:
        print("ไม่มีอะไรต้องเปลี่ยน")
        return
    if not a.yes:
        print("dry-run (ยังไม่ได้เขียนอะไร) - ตรวจรายการแล้วใส่ --yes เพื่อทำจริง")
        return
    cur = (it.get("option") or {}).get("data") or it.get("products") or it.get("data") or []
    new_list = list(cur) + [{"sku": k, "name": pm[k].get("name") or ""} for k in todo]
    new_it = dict(it)
    new_it["data"] = new_list
    new_it["products"] = new_list
    new_it["option"] = {**(it.get("option") or {}), "data": new_list}
    body = {k: f[k] for k in FORM_KEYS if k in f}
    body["items"] = [new_it if x is it else x for x in items]
    code, rep = patch_form(c, s, a.campaign, a.form, body)
    log(a.account, c.PROJECT_ID, "sku-add", f"campaign{a.campaign} form{a.form} item{a.item} +{todo}", code, rep)
    print(f"PATCH: HTTP {code} {rep[:120]}")
    # read back
    f2 = get_form(c, s, a.campaign, a.form)
    items2 = f2.get("items") or []
    problems = []
    if [x.get("id") for x in items2] != [x.get("id") for x in items]:
        problems.append(f"รายการคำถามเปลี่ยน: เดิม {len(items)} ข้อ ตอนนี้ {len(items2)} ข้อ")
    by_id = {x.get("id"): x for x in items2}
    for x in items:
        if x is it:
            continue
        y = by_id.get(x.get("id"))
        if y is None or json.dumps(y, sort_keys=True, default=str) != json.dumps(x, sort_keys=True, default=str):
            problems.append(f"คำถามอื่นเปลี่ยน: {x.get('label')}")
    got = skus_of(by_id.get(a.item) or {})
    if got != old + todo:
        problems.append(f"SKU ไม่ตรง: ได้ {got} ควรเป็น {old + todo}")
    for fld in ("data", "products"):
        if [z.get("sku") for z in (by_id.get(a.item) or {}).get(fld) or []] != old + todo:
            problems.append(f"ช่อง {fld} ไม่ตรงกับ option.data")
    if problems:
        print("!! อ่านกลับไม่ตรง:")
        for p in problems:
            print("   " + p)
        sys.exit(2)
    print(f"อ่านกลับ: ตรงกับที่ตั้งใจ - คำถาม {len(items2)} ข้อเหมือนเดิม, SKU {len(got)} ตัว")


def main():
    ap = argparse.ArgumentParser(description="CloudViu ฟอร์ม: ดู / เพิ่ม SKU")
    ap.add_argument("--account", help="บัญชี (~/.cloudviu/accounts/<ชื่อ>.json)")
    ap.add_argument("--project", help="บัญชีแบบเก่า (skill cloudviu-<project>)")
    ap.add_argument("--org", type=int, required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("form-list", help="ฟอร์มใน campaign")
    p.add_argument("--campaign", type=int, required=True)
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("form-show", help="คำถามในฟอร์ม + SKU ของคำถามแบบสินค้า")
    p.add_argument("--campaign", type=int, required=True)
    p.add_argument("--form", type=int, required=True)
    p.set_defaults(fn=cmd_show)
    p = sub.add_parser("sku-check", help="เช็ค SKU กับ product master")
    p.add_argument("--skus", nargs="+", required=True)
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("sku-add", help="เพิ่ม SKU เข้าคำถามแบบสินค้า (เขียนจริงเมื่อใส่ --yes)")
    p.add_argument("--campaign", type=int, required=True)
    p.add_argument("--form", type=int, required=True)
    p.add_argument("--item", required=True, help="id ของคำถาม (ดูจาก form-show)")
    p.add_argument("--skus", nargs="+", required=True)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_add)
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
