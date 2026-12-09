#!/usr/bin/env python3
"""
cloudviu-qr : deploy แบบ QR รายร้าน (พนักงานสแกน QR ของร้าน -> ระบบสร้าง deployment entry ให้เอง)
ใช้ login / บัญชีของ cloudviu-connector (โฟลเดอร์ข้างกัน)

  python cloudviu_qr.py --account <บัญชี> --org <id> qr-status --job <job> --from 2026-12-01 --to 2026-12-31
  python cloudviu_qr.py --account <บัญชี> --org <id> qr-create --job <job> --from 2026-12-01 --to 2026-12-31 [--outlets all|<id>...] [--limit N] [--yes]
  python cloudviu_qr.py --account <บัญชี> --org <id> [--into <ลูกค้า>-<งาน>] qr-images --job <job> --from 2026-12-01 --to 2026-12-31
  python cloudviu_qr.py --account <บัญชี> --org <id> qr-export --job <job> --from 2026-12-01 --to 2026-12-31 --out <ไฟล์.csv>

qr-status อ่านอย่างเดียว / qr-create เขียนข้อมูลจริง: dry-run เป็นค่าเริ่มต้น ต้องใส่ --yes ถึงจะสร้าง
token ใน QR = สิทธิ์ deploy เข้าร้านนั้นตามช่วงวันที่ -> ไม่ print, ไฟล์รูป/ไฟล์ token เป็นความลับ
หมายเหตุ: เป็น API ภายในของ CloudViu ไม่ใช่ API ทางการ อาจเปลี่ยนได้ทุกเมื่อ
"""
import argparse
import collections
import csv
import datetime as dt
import gzip
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
CONNECTOR_DIR = os.path.abspath(os.path.join(HERE, "..", "..", "cloudviu-connector", "scripts"))
ROUTE_QR = "routes/_app.jobs.$id.deployment-qrcodes"
LOG_PATH = os.path.join(os.environ.get("CLOUDVIU_HOME") or os.path.join(os.path.expanduser("~"), ".cloudviu"), "logs", "qr_log.csv")


def connector(account, org, into=None):
    """โหลด cloudviu.py (อ่าน --account / --org / --into จาก sys.argv ตอน import)"""
    if not os.path.isfile(os.path.join(CONNECTOR_DIR, "cloudviu.py")):
        sys.exit(f"ERROR: ไม่พบ cloudviu-connector ที่ {CONNECTOR_DIR}")
    sys.path.insert(0, CONNECTOR_DIR)
    saved, sys.argv = sys.argv, ["cloudviu.py", "--account", account, "--org", str(org)] + (["--into", into] if into else [])
    try:
        import cloudviu
    finally:
        sys.argv = saved
    return cloudviu


def post_form(c, s, url, fields):
    """POST ฟอร์ม แล้วคืน (HTTP, ข้อความ) - ถอด gzip เองทั้งกรณีสำเร็จและ error"""
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        r = s.opener.open(req, timeout=60)
        code, h, raw = r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        code, h, raw = e.code, e.headers, e.read()
    if h.get("Content-Encoding") == "gzip":
        raw = gzip.decompress(raw)
    return code, raw.decode("utf-8", "replace")


def short_reply(c, body):
    try:
        d = c.decode_turbo(body)
    except ValueError:
        return body[:200]
    return json.dumps(strip_tokens(d), ensure_ascii=False, default=str)[:200]


def strip_tokens(o):
    if isinstance(o, dict):
        return {k: ("<token>" if k == "token" else strip_tokens(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [strip_tokens(x) for x in o]
    return o


def log(account, org, action, target, code, note):
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    new = not os.path.exists(LOG_PATH)
    with open(LOG_PATH, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "account", "org", "action", "target", "http", "note"])
        w.writerow([dt.datetime.now().isoformat(timespec="seconds"), account, org, action, target, code, note])


def qr_page(c, s, job):
    """QR ทั้งหมดของ job + ร้านของโปรเจกต์ + ข้อมูล job (token อยู่ใน item - ห้าม print)"""
    items, outlets, page, job_meta = [], {}, 1, {}
    while True:
        d = c.fetch_json(s, f"/jobs/{job}/deployment-qrcodes", ROUTE_QR, {"page": page, "limit": 100})
        job_meta = d.get("job") or job_meta
        for o in d.get("outlets") or []:
            outlets[o["id"]] = o
        qr = d.get("qrcodes") or {}
        items += qr.get("items") or []
        if page >= int((qr.get("meta") or {}).get("totalPages") or 1):
            return items, outlets, job_meta
        page += 1
        if page > 200:
            c.die("จำนวนหน้า QR ผิดปกติ - หยุดไว้ก่อน")


def d10(v):
    return str(v or "")[:10]


def covers(q, start, end):
    return d10(q.get("startAt")) <= start and d10(q.get("endAt")) >= end


def overlaps(q, start, end):
    return d10(q.get("startAt")) <= end and d10(q.get("endAt")) >= start


def store_code(o):
    return str(o.get("storeCode") or o.get("internationalCode") or "")


def check_range(c, a):
    try:
        s, e = dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)
    except ValueError:
        c.die("วันที่ต้องเป็น YYYY-MM-DD")
    if e < s:
        c.die("--from ต้องไม่เกิน --to")


def job_guard(c, job_meta, a):
    """เงื่อนไขที่ต้องผ่านก่อนสร้าง QR"""
    proj_end = d10((job_meta.get("project") or {}).get("endAt"))
    if proj_end and a.end > proj_end:
        c.die(f"ช่วง {a.start} -> {a.end} เลยวันสิ้นสุดโปรเจกต์ ({proj_end}) - ไม่สร้าง")
    if not job_meta.get("selfDeployment"):
        print("!! job นี้ปิด selfDeployment - ทุก job ที่เห็นว่าใช้ QR ได้จริงเปิดค่านี้ไว้ "
              "ให้ admin เปิดใน CloudViu ก่อน หรือลองกับ job Test 1 ร้านก่อน")


# ------------------------------------------------------------------ commands
def cmd_status(c, s, a):
    check_range(c, a)
    items, outlets, job = qr_page(c, s, a.job)
    active = {oid: o for oid, o in outlets.items() if (o.get("status") or "") == "active"}
    rows = []
    for oid, o in sorted(outlets.items(), key=lambda kv: (kv[1].get("name") or "")):
        qs = [q for q in items if q.get("outletId") == oid and overlaps(q, a.start, a.end)]
        full = [q for q in qs if covers(q, a.start, a.end)]
        scans = sum(len(q.get("logs") or []) for q in qs)
        rows.append({"outletId": oid, "storeCode": store_code(o), "outlet": o.get("name") or "", "outletStatus": o.get("status") or "",
                     "qrIds": " ".join(str(q["id"]) for q in qs),
                     "qrRanges": " ".join(f"{d10(q.get('startAt'))}..{d10(q.get('endAt'))}" for q in qs),
                     "coversWholeRange": "Y" if full else ("partly" if qs else "N"),
                     "team": " ".join(str((q.get("team") or {}).get("name") or "") for q in qs if q.get("team")),
                     "scans": scans})
    print(f"job {a.job} {job.get('name') or ''} | selfDeployment={'เปิด' if job.get('selfDeployment') else 'ปิด'} "
          f"| โปรเจกต์ถึง {d10((job.get('project') or {}).get('endAt')) or '-'}")
    n_full = sum(1 for r in rows if r["coversWholeRange"] == "Y" and r["outletStatus"] == "active")
    n_part = sum(1 for r in rows if r["coversWholeRange"] == "partly" and r["outletStatus"] == "active")
    n_none = sum(1 for r in rows if r["coversWholeRange"] == "N" and r["outletStatus"] == "active")
    print(f"ช่วง {a.start} -> {a.end} | ร้าน active {len(active)}: มี QR ครบช่วง {n_full}, บางช่วง {n_part}, ยังไม่มี {n_none}"
          f" | QR ทั้ง job {len(items)} อัน")
    dup = [r for r in rows if len(r["qrIds"].split()) > 1]
    if dup:
        print(f"!! ร้านที่มี QR ทับช่วงนี้มากกว่า 1 อัน: {len(dup)} ร้าน (เช่น outlet {dup[0]['outletId']})")
    for r in rows[:a.show]:
        if r["outletStatus"] == "active":
            print(f"  {r['outletId']:>7} | {r['storeCode'][:12]:<12} | {r['outlet'][:34]:<34} | {r['coversWholeRange']:<6} | "
                  f"{r['qrRanges'] or '-'} | scans {r['scans']}")
    if len(rows) > a.show:
        print(f"  ... อีก {len(rows) - a.show} ร้าน (ดูครบในไฟล์)")
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["outletId"])
            w.writeheader()
            w.writerows(rows)
        print(f"-> {a.out} (ไม่มี token)")


def cmd_create(c, s, a):
    check_range(c, a)
    items, outlets, job = qr_page(c, s, a.job)
    targets = sorted(outlets) if a.outlets == ["all"] else [int(x) for x in a.outlets]
    bad = [o for o in targets if o not in outlets]
    if bad:
        c.die(f"outletId {bad} ไม่อยู่ในโปรเจกต์นี้ - ไม่สร้าง")
    inactive = [o for o in targets if (outlets[o].get("status") or "") != "active"]
    if inactive and not a.include_inactive:
        print(f"ข้ามร้านที่ไม่ active {len(inactive)} ร้าน: {dict(collections.Counter(outlets[o].get('status') for o in inactive))}")
        targets = [o for o in targets if o not in inactive]
    job_guard(c, job, a)
    todo, skip = [], []
    for oid in targets:
        (skip if any(q.get("outletId") == oid and covers(q, a.start, a.end) for q in items) else todo).append(oid)
    if a.limit:
        todo = todo[:a.limit]
    print(f"project {c.PROJECT_ID} | job {a.job} {job.get('name') or ''} | {a.start} -> {a.end}")
    print(f"ร้านที่เลือก {len(targets)} | มี QR ครอบคลุมช่วงนี้แล้ว (ข้าม) {len(skip)} | จะสร้าง {len(todo)}")
    for oid in todo:
        o = outlets[oid]
        print(f"  จะสร้าง: outlet {oid} | {store_code(o) or '-'} | {o.get('name')}")
    if not todo:
        return
    if not a.yes:
        print("dry-run (ยังไม่ได้สร้างอะไร) - ตรวจรายการแล้วใส่ --yes เพื่อสร้างจริง")
        return
    made = 0
    for oid in todo:
        payload = {"jobId": int(a.job), "outletId": oid, "startAt": a.start, "endAt": a.end}
        code, body = post_form(c, s, f"{c.BASE}/jobs/{a.job}.data",
                               {"action": "generate-job-deployment-qrcode", "data": json.dumps(payload)})
        first = c.fetch_json(s, f"/jobs/{a.job}/deployment-qrcodes", ROUTE_QR, {"page": 1})
        after = (first.get("qrcodes") or {}).get("items") or []
        new = [q for q in after if q.get("outletId") == oid and covers(q, a.start, a.end)]
        if not new:
            after, _, _ = qr_page(c, s, a.job)
            new = [q for q in after if q.get("outletId") == oid and covers(q, a.start, a.end)]
        ok = bool(new)
        made += ok
        print(f"  outlet {oid}: HTTP {code} | อ่านกลับ: "
              f"{'สร้างแล้ว qrId ' + str([q['id'] for q in new]) if ok else 'ไม่พบ - ไม่สำเร็จ ' + short_reply(c, body)}")
        log(a.account, c.PROJECT_ID, "qr-create", f"job{a.job} outlet{oid} {a.start}..{a.end}", code,
            f"qrIds={[q['id'] for q in new]}")
        if not ok:
            c.die(f"หยุด - สร้างไม่สำเร็จ (สร้างไปแล้ว {made} ร้าน) ตรวจก่อนลองใหม่")
        time.sleep(0.3)
    print(f"สร้างแล้ว {made} ร้าน | log: {LOG_PATH}")


def selected_qrs(c, s, a):
    items, outlets, job = qr_page(c, s, a.job)
    rows = []
    for q in items:
        if not overlaps(q, a.start, a.end) or not q.get("token"):
            continue
        o = outlets.get(q.get("outletId"), {})
        code, name = store_code(o), str(o.get("name") or "")
        if code and name.startswith(code + " "):
            name = name[len(code) + 1:]
        rows.append({"outletId": q.get("outletId"), "storeCode": code, "outlet": name, "province": o.get("province") or "",
                     "jobId": a.job, "qrId": q.get("id"), "startAt": d10(q.get("startAt")), "endAt": d10(q.get("endAt")),
                     "token": q.get("token")})
    rows.sort(key=lambda r: (r["province"], r["outlet"]))
    return rows, job


def out_folder(c, a, kind):
    if getattr(a, "out", None):
        return a.out
    base = c.DEFAULT_OUT if getattr(c, "DEFAULT_OUT", None) else os.path.join(os.getcwd(), "out")
    return os.path.join(base, f"qr_job{a.job}_{a.start}_{a.end}" + ("" if kind == "images" else ".csv"))


def cmd_export(c, s, a):
    check_range(c, a)
    rows, _ = selected_qrs(c, s, a)
    path = out_folder(c, a, "csv")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["outletId", "storeCode", "outlet", "province", "jobId", "qrId", "startAt", "endAt", "token"])
        w.writeheader()
        w.writerows(rows)
    print(f"QR ที่ทับช่วง {a.start} -> {a.end}: {len(rows)} อัน (ร้าน {len({r['outletId'] for r in rows})}) -> {path}")
    print("!! ไฟล์นี้มี token (= สิทธิ์ deploy) - ห้ามแชร์แบบ Anyone with the link / ห้ามอัปโหลดที่อื่น ใช้เสร็จแล้วลบ")


THAI_FONTS = [  # ฟอนต์ที่มีภาษาไทย (Windows / macOS / Linux)
    r"C:\Windows\Fonts\LeelawUI.ttf", r"C:\Windows\Fonts\leelawad.ttf", r"C:\Windows\Fonts\tahoma.ttf",
    "/System/Library/Fonts/Supplemental/Tahoma.ttf", "/Library/Fonts/Tahoma.ttf", "/System/Library/Fonts/Thonburi.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf", "/usr/share/fonts/truetype/tlwg/Garuda.ttf",
]
THAI_FONTS_BOLD = [r"C:\Windows\Fonts\leelawdb.ttf", r"C:\Windows\Fonts\tahomabd.ttf"]


def _font(size, bold=False):
    from PIL import ImageFont
    for p in (THAI_FONTS_BOLD if bold else []) + THAI_FONTS:
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size), True
            except OSError:
                continue
    return ImageFont.load_default(), False


_UPPER = set("ัิีึื็ํ")   # สระบน ั ิ ี ึ ื ็ ํ
_TONE = set("่้๊๋์")                # วรรณยุกต์ ่ ้ ๊ ๋ ์


def _split_marks(text):
    """Pillow ที่ไม่มี raqm วาดวรรณยุกต์ทับสระบนที่ตำแหน่งเดียวกัน (ที่ -> ที) - แยกวรรณยุกต์พวกนั้นออกไปวาดยกขึ้นเอง"""
    main, marks = "", []
    for i, ch in enumerate(text):
        if ch in _TONE and i and text[i - 1] in _UPPER:
            marks.append((len(main), ch))
        else:
            main += ch
    return main, marks


def _draw_thai(d, xy, text, font, size, fill):
    x, y = xy
    main, marks = _split_marks(text)
    d.text((x, y), main, fill=fill, font=font)
    for pos, ch in marks:
        d.text((x + d.textlength(main[:pos], font=font), y - int(size * 0.30)), ch, fill=fill, font=font)


def _wrap(draw, text, font, width):
    """ตัดบรรทัดตามความกว้าง (ภาษาไทยไม่มีช่องว่าง - ตัดทีละตัวอักษรเมื่อคำยาวเกิน)"""
    out, line = [], ""
    for ch in text:
        if draw.textlength(line + ch, font=font) <= width:
            line += ch
            continue
        cut = line.rfind(" ")
        if cut > len(line) * 0.5:
            out.append(line[:cut]); line = line[cut + 1:] + ch
        else:
            out.append(line); line = ch
    if line:
        out.append(line)
    return out


def qr_png(text, path, caption=None):
    """รูป QR + ข้อความใต้ QR: caption = [(ข้อความ, ขนาด, ตัวหนา), ...] ต้องมี qrcode + Pillow ถึงจะใส่ข้อความได้"""
    try:
        import qrcode
        from PIL import Image, ImageDraw
    except ImportError:
        try:
            import segno
        except ImportError:
            return False
        segno.make(text, error="m").save(path, scale=10, border=4)
        if caption:
            print("!! ไม่มี Pillow - รูปไม่มีชื่อร้าน/วันที่ (ติดตั้ง: python -m pip install qrcode[pil])")
        return True
    qr = qrcode.make(text, box_size=10, border=4).convert("RGB")
    if not caption:
        qr.save(path)
        return True
    W, pad = max(qr.width, 600), 24
    probe = ImageDraw.Draw(Image.new("RGB", (W, 10), "white"))
    blocks, thai_ok = [], True
    for txt, size, bold in caption:
        f, ok = _font(size, bold)
        thai_ok &= ok
        for ln in _wrap(probe, str(txt), f, W - 2 * pad):
            blocks.append((ln, f, int(size * 1.35), size))
    if not thai_ok:
        print("!! ไม่พบฟอนต์ภาษาไทยในเครื่อง - ข้อความใต้ QR อาจอ่านไม่ออก")
    H = qr.height + sum(b[2] for b in blocks) + pad * 2
    img = Image.new("RGB", (W, H), "white")
    img.paste(qr, ((W - qr.width) // 2, 0))
    d = ImageDraw.Draw(img)
    y = qr.height + pad // 2
    for ln, f, h, size in blocks:
        width = d.textlength(_split_marks(ln)[0], font=f)
        _draw_thai(d, ((W - width) / 2, y), ln, f, size, (20, 20, 20))
        y += h
    d.rectangle([0, 0, W - 1, H - 1], outline=(160, 160, 160), width=2)
    img.save(path)
    return True


def th_date(iso):
    y, m, d = iso.split("-")
    return f"{int(d)}/{int(m)}/{y}"


def cmd_images(c, s, a):
    check_range(c, a)
    rows, job = selected_qrs(c, s, a)
    if not rows:
        print("ไม่มี QR ในช่วงนี้ - สร้างก่อนด้วย qr-create")
        return
    folder = out_folder(c, a, "images")
    os.makedirs(folder, exist_ok=True)
    project = str((job.get("project") or {}).get("name") or f"Project {c.PROJECT_ID}").strip()
    cards = []
    for r in rows:
        fname = re.sub(r'[\\/:*?"<>|\s]+', "_", f"{r['storeCode'] or r['outletId']}_{r['outlet']}")[:80] + f"_{r['startAt']}_{r['endAt']}.png"
        caption = [(project, 26, False),
                   (r["outlet"], 34, True),
                   (" ".join(x for x in (r["storeCode"], r["province"]) if x), 24, False),
                   (f"ใช้ได้ {th_date(r['startAt'])} - {th_date(r['endAt'])}", 28, True)]
        if not qr_png(r["token"], os.path.join(folder, fname), caption):
            sys.exit("ERROR: ไม่มีไลบรารีทำรูป QR - ให้ผู้ใช้รัน `python -m pip install qrcode[pil]` (หรือ segno) แล้วลองใหม่")
        cards.append((fname, r))
    page = ["<!doctype html><meta charset='utf-8'><title>QR deploy</title>",
            "<style>body{font-family:Tahoma,sans-serif;margin:16px}.g{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}"
            ".c{text-align:center;page-break-inside:avoid}.c img{width:100%;max-width:300px}"
            ".s{font-size:12px;color:#333}</style>",
            f"<h3>{html.escape(project)} / {html.escape(str(job.get('name') or ''))} (job {a.job}) ช่วง {a.start} ถึง {a.end}</h3>",
            "<p class='s'>สแกนด้วยแอป CloudViu ที่ร้านตามชื่อบนการ์ด / QR นี้ให้สิทธิ์เข้างาน - ห้ามโพสต์หรือส่งต่อในกลุ่มที่มีคนนอก</p><div class='g'>"]
    for fname, r in cards:   # ชื่อโปรเจกต์ ร้าน และวันที่อยู่ในรูปแล้ว
        page.append(f"<div class='c'><img src='{html.escape(fname)}' alt='{html.escape(r['outlet'])}'></div>")
    page.append("</div>")
    with open(os.path.join(folder, "print.html"), "w", encoding="utf-8") as f:
        f.write("\n".join(page))
    print(f"รูป QR {len(cards)} ร้าน + หน้าพิมพ์ print.html -> {folder}")
    print("!! รูป QR = สิทธิ์ deploy เข้าร้านนั้น - ส่งให้ recruiter/พนักงานของร้านนั้นเท่านั้น ห้ามโพสต์ในกลุ่มที่มีคนนอก")


def main():
    ap = argparse.ArgumentParser(description="CloudViu deploy แบบ QR รายร้าน")
    ap.add_argument("--account", required=True, help="บัญชีของ cloudviu-connector (~/.cloudviu/accounts/<ชื่อ>.json)")
    ap.add_argument("--org", type=int, required=True, help="เลขโปรเจกต์ (organizationId)")
    ap.add_argument("--into", help="<ลูกค้า>-<งาน> ใน WHL workspace -> ผลลัพธ์ลง projects/<ชื่อ>/02_data")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn, hlp in (("qr-status", cmd_status, "ร้านไหนมี/ไม่มี QR ในช่วงนี้ + จำนวนสแกน (อ่านอย่างเดียว)"),
                          ("qr-create", cmd_create, "สร้าง QR รายร้าน (dry-run เป็นค่าเริ่มต้น ใส่ --yes เพื่อสร้างจริง)"),
                          ("qr-images", cmd_images, "รูป QR รายร้าน (PNG) + หน้าพิมพ์ print.html"),
                          ("qr-export", cmd_export, "ไฟล์ CSV ที่มี token (ความลับ)")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--job", type=int, required=True)
        p.add_argument("--from", dest="start", required=True, help="YYYY-MM-DD")
        p.add_argument("--to", dest="end", required=True, help="YYYY-MM-DD")
        p.set_defaults(fn=fn)
        if name == "qr-status":
            p.add_argument("--out", help="บันทึกผลเป็น CSV (ไม่มี token)")
            p.add_argument("--show", type=int, default=40, help="แสดงกี่ร้านบนจอ")
        elif name == "qr-create":
            p.add_argument("--outlets", nargs="+", default=["all"], help="all หรือ outletId หลายตัว")
            p.add_argument("--limit", type=int, default=0, help="สร้างไม่เกินกี่ร้าน (ลองทีละน้อยก่อน)")
            p.add_argument("--include-inactive", action="store_true", help="รวมร้านที่ status ไม่ใช่ active")
            p.add_argument("--yes", action="store_true", help="สร้างจริง (ไม่ใส่ = แสดงรายการเฉยๆ)")
        else:
            p.add_argument("--out", help="ไฟล์/โฟลเดอร์ผลลัพธ์ (ค่าเริ่มต้น โฟลเดอร์ out ของบัญชี หรือ 02_data ของ --into)")
    a = ap.parse_args()
    c = connector(a.account, a.org, a.into)
    s = c.login()
    a.fn(c, s, a)


if __name__ == "__main__":
    main()
