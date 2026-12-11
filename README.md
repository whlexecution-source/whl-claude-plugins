# WHL Claude Code plugins

ปลั๊กอิน Claude Code ภายใน Whiteline Activation - ติดตั้งครั้งเดียว อัปเดตจาก repo นี้ได้ทุกคน

| plugin | มีอะไร |
|---|---|
| `whl-data` | `whl-setup` (checklist ตั้งค่าเครื่อง), `whl-workspace` (โครงโฟลเดอร์งานมาตรฐาน), `cloudviu-connector` (CloudViu job-records + attendance API + แผน deploy, อ่านอย่างเดียว), `cloudviu-qr` (deploy แบบ QR รายร้าน - เขียนข้อมูลจริง, dry-run ก่อน), `cloudviu-deploy` (วางแผน deploy แทน data admin - เขียนข้อมูลจริง, dry-run ก่อน), `cloudviu-team` (ทีม: เพิ่ม/ถอด/ย้าย/ตั้ง supervisor, ใครยังไม่มีทีม - เขียนข้อมูลจริง, dry-run ก่อน), `cloudviu-form` (ดูฟอร์ม + เพิ่ม SKU เข้าคำถามแบบสินค้า - เขียนข้อมูลจริง, dry-run ก่อน), `cloudviu-product` (product master: สร้าง/แก้/ปิด/ลบสินค้าทีละตัว - เขียนข้อมูลจริง, dry-run ก่อน), `gas-connect` (แก้ Apps Script ผ่าน Chrome) - คำสั่งที่เขียนข้อมูลจริงทุกตัวทวนตามแบบฟอร์มเดียวกัน และ hook ให้ผู้ใช้กดอนุญาตเองก่อน `--yes` ทุกครั้ง |

## ติดตั้ง (ผู้ใช้ทั่วไป)
คู่มือฉบับเต็มพร้อมวิธีแก้ปัญหา: [คู่มือตั้งค่า Claude สำหรับ Data Admin](https://docs.google.com/document/d/1LfY9pchbsLAxZKADUNdz0I9QJ7gyt3Bn9ojCRrIRLhU/edit) (เปิดได้เฉพาะบัญชีองค์กร)

0. ติดตั้ง **Git for Windows** จาก https://git-scm.com/download/win (กด Next ตามค่าเริ่มต้นได้ทั้งหมด หรือให้ทีม IT ติดตั้ง)
   แล้วปิดแอป Claude ให้สนิทและเปิดใหม่ - ไม่มี Git จะเพิ่ม marketplace ไม่ได้ ("Git is required to add marketplaces")
1. ใน Claude Code พิมพ์ (repo เป็น public ไม่ต้อง login GitHub)
   ```
   /plugin marketplace add whlexecution-source/whl-claude-plugins
   /plugin install whl-data@whl-marketplace
   ```
2. เริ่ม session ใหม่ แล้วพิมพ์ `/whl-data:whl-setup` (หรือบอก Claude ว่า "ตรวจการตั้งค่า WHL") - Claude จะตรวจทีละข้อและพาแก้
   ข้อแรกคือสร้าง workspace `~/WHL` (Claude ขออนุญาตก่อน)
3. **ปิด session นี้ แล้วเปิด Claude Code ใหม่โดยเลือกโฟลเดอร์ `~/WHL`** (ในแอป: ตอนเริ่ม session ใหม่ให้เลือกโฟลเดอร์ `C:\Users\<ชื่อคุณ>\WHL`)
   แล้วพิมพ์ `/whl-data:whl-setup` อีกครั้งเพื่อทำข้อที่เหลือ
   - เหตุผล: กติกาใน `~/WHL/CLAUDE.md` (โครงโฟลเดอร์ ความปลอดภัย) และการบันทึกไฟล์ลง project จะทำงานเฉพาะเมื่อเปิด Claude Code ที่ `~/WHL` เท่านั้น
4. ต่อจากนี้ **เปิด Claude Code ที่ `~/WHL` ทุกครั้ง** ที่ทำงานข้อมูล

## Checklist ที่ทุกคนต้องผ่าน
- [ ] Git for Windows (ต้องมีก่อนติดตั้ง plugin)
- [ ] Workspace มาตรฐาน `~/WHL` และเปิด Claude Code ใหม่ที่โฟลเดอร์นี้แล้ว (ต่อไปเปิดที่นี่เสมอ) - ดูโครงด้านล่าง
- [ ] Python 3.9+ และ `keyring`
- [ ] CloudViu: login ด้วยบัญชีของตัวเอง (`--account <ชื่อ> login`) แล้ว `doctor` ผ่าน
- [ ] Google Drive connector (บัญชี @whitelineactivation.com)
- [ ] Google Sheets connector (บัญชี @whitelineactivation.com)
- [ ] Claude in Chrome extension + script.google.com เปิดด้วยบัญชีงาน (สำหรับ Apps Script)
- [ ] (เฉพาะผู้พัฒนาที่จะส่งงานแก้เข้า repo) `gh auth status` ผ่าน

## โครงโฟลเดอร์งานมาตรฐาน (เหมือนกันทุกคน)
```
~/WHL/                          เปิด Claude Code ที่นี่
├─ CLAUDE.md                    กติกาสำหรับ Claude
├─ projects/<ลูกค้า>-<งาน>/       เช่น brand-a-osa
│   ├─ 01_input/   ไฟล์ที่ได้รับ
│   ├─ 02_data/    ข้อมูลดิบที่ดึงมา (CloudViu --into <ลูกค้า>-<งาน>)
│   ├─ 03_output/  ไฟล์ส่งงาน
│   ├─ scripts/    สคริปต์ / Apps Script
│   └─ NOTES.md    ข้อมูลอ้างอิงของงาน
├─ templates/
└─ _scratch/       ไฟล์ชั่วคราว
```
ชื่อไฟล์: `<ลูกค้า>_<เนื้อหา>_<YYYY-MM-DD>.xlsx` / ห้ามเก็บ workspace ใน OneDrive หรือ Drive ที่ซิงก์

## อัปเดต (2 คำสั่ง แล้วปิด-เปิดแอปใหม่)
```
/plugin marketplace update whl-marketplace
/plugin update whl-data@whl-marketplace
```
แล้ว**ปิดแอป Claude ให้สนิทและเปิดใหม่** (plugin เปลี่ยนเวอร์ชันหลังรีสตาร์ต)
- คำสั่งแรกแค่ดึงรายการล่าสุดจาก GitHub **ยังไม่ได้อัปเดต plugin ที่ติดตั้งอยู่** - ต้องมีคำสั่งที่สองเสมอ
  (`claude plugin list` อาจแสดงเลขเวอร์ชันใหม่ทั้งที่ตัวที่ใช้อยู่ยังเป็นตัวเก่า อย่าเชื่อเลขนั้นอย่างเดียว)
- ถ้าพิมพ์ในแชทไม่ได้ ใช้เทอร์มินัล (PowerShell) แทน: `claude plugin marketplace update whl-marketplace` แล้ว `claude plugin update whl-data@whl-marketplace`
- เปิดอัปเดตอัตโนมัติได้ที่ `/plugin` > Marketplaces > whl-marketplace > Enable auto-update - ถ้าเปิดแอปใหม่แล้วยังไม่เห็น skill ใหม่ ให้ทำ 2 คำสั่งด้านบน
- plugin จะมีของใหม่ให้อัปเดตเมื่อเลข `version` ใน `plugins/whl-data/.claude-plugin/plugin.json` เปลี่ยน

## ทั้งทีมใน repo งานเดียวกัน (ไม่บังคับ)
ใส่ใน `.claude/settings.json` ของ repo งาน แล้ว Claude Code จะเสนอให้ติดตั้งเมื่อเปิดโฟลเดอร์นั้น
```json
{
  "extraKnownMarketplaces": {
    "whl-marketplace": { "source": { "source": "github", "repo": "whlexecution-source/whl-claude-plugins" } }
  },
  "enabledPlugins": { "whl-data@whl-marketplace": true }
}
```

## ความปลอดภัย
- repo นี้ **ห้ามมี** รหัสผ่าน token cookie ข้อมูลลูกค้า หรือไฟล์ผลลัพธ์ (CSV/Excel) - ดู `.gitignore`
- รหัส CloudViu อยู่ใน Credential Manager ของแต่ละเครื่อง / ข้อมูลบัญชีอยู่ที่ `~/.cloudviu/` ไม่อยู่ใน repo
- repo นี้เป็น **public** - ทุกอย่างที่ push ขึ้นมาคนทั่วไปเห็น ห้ามมีชื่อลูกค้า เลขโปรเจกต์ลูกค้า หรือข้อมูลภายใน
- ทุกการแก้ต้องผ่าน Pull Request และให้คนที่มีพื้นฐานเทคนิครีวิวก่อน merge
- ควรให้ทีม IT ตรวจสอบก่อนใช้งานจริง
