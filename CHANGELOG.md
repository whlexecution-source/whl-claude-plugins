# Changelog

## whl-data 0.6.0 (2026-12-09)
- skill ใหม่ `cloudviu-deploy`: วางแผน deploy แทน data admin
  `deploy-copy` (คัดลอกแผนวันหนึ่งไปวันอื่น), `deploy-file` (จาก CSV date/outletId/userId), `deploy-delete` (ลบ entry ที่ยังไม่เริ่มงาน)
  dry-run เป็นค่าเริ่มต้น, เติมเฉพาะช่องว่างในเทมเพลตที่ระบบเติมแผนเดิมมาให้, อ่านกลับทุกครั้ง (เพิ่มครบ/แผนเดิมหาย/ซ้ำ/จำนวน) แล้วหยุดถ้าผิด
  กัน: ย้อนหลัง, วันที่เริ่มงานแล้ว, เลยวันจบโปรเจกต์, เปลี่ยนคนในร้านที่มีคน, คนเดียวหลายร้านในวันเดียว
  ทดสอบจริงบน job ทดสอบ: เพิ่มลงวันว่าง, เพิ่มลงวันที่มีแผน (แผนเดิมไม่หาย ไม่ซ้ำ เลข entry เดิม), ลบ

## whl-data 0.5.1 (2026-12-09)
- `cloudviu-qr` `qr-images`: รูป QR แต่ละร้านมีชื่อโปรเจกต์ ชื่อร้าน รหัสร้าน/จังหวัด และช่วงวันที่ใช้ได้อยู่ในรูป (ส่งทีละรูปได้)
  วาดวรรณยุกต์บนสระบนให้ถูก (Pillow ที่ไม่มี raqm วาดทับกัน เช่น ที่ -> ที) / `print.html` แสดงแค่รูป

## whl-data 0.5.0 (2026-12-09)
- skill ใหม่ `cloudviu-qr`: deploy แบบ QR รายร้าน
  `qr-status` (ร้านไหนมี/ไม่มี QR + จำนวนสแกน, อ่านอย่างเดียว), `qr-create` (dry-run เป็นค่าเริ่มต้น, `--yes` สร้างจริง, อ่านกลับทุกร้าน, log),
  `qr-images` (PNG ต่อร้าน + หน้าพิมพ์), `qr-export` (ไฟล์ token - ความลับ)
  กันช่วงวันที่เลยวันสิ้นสุดโปรเจกต์ / ข้ามร้านที่มี QR แล้ว / ข้ามร้านไม่ active / เตือนเมื่อ job ปิด selfDeployment

## whl-data 0.4.0 (2026-12-09)
- `cloudviu-connector` 2.3.0: คำสั่ง `roster` แผน deploy ว่าใครลงร้านไหนวันไหน + เช็คอินจริง (deployment-entries, อ่านอย่างเดียว)
  ได้ 3 CSV (รายการ / คน x วัน / ร้าน x วัน) และเตือนวันที่มีแผนแต่ไม่มีใครเข้า, แผนที่ไม่มา, deploy ช้า
- `cloudviu-connector` 2.2.1: รองรับรูปแบบรูปใหม่ `{image:[{uri}]}`, แจ้งชัดเมื่อ CloudViu ระงับ login (HTTP 429), รับบัญชีที่เป็นเลข ID

## whl-data 0.3.1 (2026-11-30)
- `whl-setup`: ลิงก์คู่มือตั้งค่าฉบับเต็ม (Google Docs เฉพาะบัญชีองค์กร) ส่งให้ผู้ใช้ตอนเริ่ม setup และตอนติดขั้นไหน
- README: ลิงก์คู่มือ + Git for Windows เป็นขั้นที่ 0

## whl-data 0.3.0 (2026-11-27)
- `cloudviu-connector` 2.2.0: คำสั่ง `profile` (job เก็บข้อมูล/เช็คอินอย่างเดียว, ฟอร์ม-คำถาม-ตัวเลือก, ราคาต่อชิ้นหรือยอดรวม,
  สิ่งที่เปลี่ยนจากรอบก่อน) + ตรวจความผิดปกติอัตโนมัติหลัง `records` / `attendance` (ไม่เรียก API เพิ่ม, ปิดด้วย `--no-check`)
- `whl-workspace`: คำสั่ง `add` คัดลอกไฟล์ที่ผู้ใช้แนบเข้า `01_input/` (ไม่ย้าย ไม่เขียนทับ) และจดใน NOTES.md
- `CLAUDE.md` แม่แบบ: กติกาไฟล์แนบ, เปิด project ครั้งแรกให้รัน profile, แจ้งผู้ใช้เมื่อผลตรวจขึ้น ⚠️

## whl-data 0.2.1 (2026-11-26)
- เปลี่ยนตัวอย่างในโค้ดและเอกสารเป็นชื่อกลาง (brand-a, <บัญชี>, <id>) ไม่มีชื่อลูกค้า

## whl-data 0.2.0 (2026-11-26)
- ใหม่ `whl-workspace`: โครงโฟลเดอร์งานมาตรฐาน `~/WHL/projects/<ลูกค้า>-<งาน>/{01_input,02_data,03_output,scripts}` + NOTES.md + CLAUDE.md กติกาองค์กร
  (คำสั่ง init / new / check / list - ไม่ลบไม่เขียนทับไฟล์เดิม, ปฏิเสธโฟลเดอร์ที่ซิงก์ cloud)
- `cloudviu-connector`: `--into <ลูกค้า>-<งาน>` เขียนผลลัพธ์ลง `02_data/` ของ project / ไม่ใส่ = `_scratch/`
- `whl-setup`: เพิ่มข้อ 0 ตรวจ workspace

## whl-data 0.1.0 (2026-11-26)
- `cloudviu-connector` 2.1.0: login ด้วยบัญชีของผู้ใช้ (`--account`, เก็บที่ `~/.cloudviu`), สแกนโปรเจกต์ที่เข้าได้,
  `records` (job-records API), `attendance` (attendance API, ตัดชื่อ/รูป/พิกัดเป็นค่าเริ่มต้น), `doctor`
- `gas-connect`: อ่าน/แก้ Apps Script ผ่าน Claude in Chrome
- `whl-setup`: checklist ตั้งค่าเครื่อง (Python, CloudViu, Google Drive, Google Sheets, Apps Script, GitHub)
