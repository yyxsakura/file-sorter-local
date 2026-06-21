import os
import re
import uuid
import shutil
import socket
import zipfile
import tempfile
import requests
from datetime import datetime
from pathlib import Path
from base64 import b64encode
from urllib.parse import quote

from flask import (
    Flask, request, render_template, send_file,
    jsonify, abort
)

# ──────────────────────────────────────────────
# 配置
# ──────────────────────────────────────────────
# 文件保存到 D:\文件归档（可手动修改此路径）
# 如果 D 盘不存在，则保存到脚本同级目录
import sys
if getattr(sys, 'frozen', False):
    # .exe 运行模式
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).parent

ARCHIVE_DRIVE  = "D:\\"
ARCHIVE_FOLDER  = "文件归档"
ARCHIVE_PATH    = Path(ARCHIVE_DRIVE) / ARCHIVE_FOLDER

# 如果 D 盘不存在，则使用脚本同级目录
if not Path(ARCHIVE_DRIVE).exists():
    ARCHIVE_PATH = BASE_DIR / ARCHIVE_FOLDER

UPLOAD_DIR = ARCHIVE_PATH
UPLOAD_DIR.mkdir(exist_ok=True)

ALLOWED_EXT = {'.jpg', '.jpeg', '.png', '.gif', '.bmp',
               '.tiff', '.webp', '.pdf'}
MAX_CONTENT = 50 * 1024 * 1024   # 50 MB

app = Flask(__name__)
app.secret_key = os.urandom(32)
app.config['MAX_CONTENT_LENGTH'] = MAX_CONTENT

# ──────────────────────────────────────────────
# 百度 OCR（从 config.txt 或环境变量读取）
# ──────────────────────────────────────────────
def load_config():
    # .exe 模式下从 exe 同级目录读，开发模式下从脚本同级目录读
    if getattr(sys, 'frozen', False):
        cfg_file = Path(sys.executable).parent / "config.txt"
    else:
        cfg_file = BASE_DIR / "config.txt"
    cfg = {}
    if cfg_file.exists():
        for line in cfg_file.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if '=' in line and not line.startswith('#'):
                k, v = line.split('=', 1)
                cfg[k.strip()] = v.strip()
    return cfg

_cfg = load_config()
BAIDU_API_KEY    = _cfg.get("BAIDU_OCR_API_KEY", os.getenv("BAIDU_OCR_API_KEY", "YUD5AaCg71OwpAO1hT9JexqF"))
BAIDU_SECRET_KEY = _cfg.get("BAIDU_OCR_SECRET_KEY", os.getenv("BAIDU_OCR_SECRET_KEY", "bhklJgz0iwRMd23A2hszWMO1zslTP0DN"))


def get_baidu_token() -> str:
    url = "https://aip.baidubce.com/oauth/2.0/token"
    try:
        r = requests.get(url, params={
            "grant_type":    "client_credentials",
            "client_id":     BAIDU_API_KEY,
            "client_secret": BAIDU_SECRET_KEY,
        }, timeout=10)
        r.raise_for_status()
        return r.json().get("access_token", "")
    except Exception as e:
        print(f"[百度OCR] 获取token失败: {e}")
        return ""


def ocr_with_baidu(image_path: Path) -> str:
    token = get_baidu_token()
    if not token:
        return "[百度OCR获取token失败]"
    with open(image_path, "rb") as f:
        img_b64 = b64encode(f.read()).decode()
    url = f"https://aip.baidubce.com/rest/2.0/ocr/v1/accurate_basic?access_token={token}"
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    data = f"image={quote(img_b64)}"
    try:
        r = requests.post(url, headers=headers, data=data, timeout=30)
        r.raise_for_status()
        result = r.json()
        if "words_result" not in result:
            return f"[百度OCR错误: {result.get('error_msg', '未知错误')}]"
        return "\n".join(item["words"] for item in result["words_result"]).strip()
    except Exception as e:
        return f"[百度OCR调用失败: {e}]"


def ocr_image(path: Path) -> str:
    return ocr_with_baidu(path)


def ocr_pdf(path: Path) -> str:
    try:
        import fitz
        doc = fitz.open(str(path))
        texts = []
        for page in doc:
            pix = page.get_pixmap(dpi=150)
            tmp_img = path.parent / f"_tmp_ocr_{uuid.uuid4().hex}.png"
            pix.save(str(tmp_img))
            text = ocr_with_baidu(tmp_img)
            tmp_img.unlink(missing_ok=True)
            if text and not text.startswith("["):
                texts.append(text)
        return "\n".join(texts).strip() if texts else "[PDF无文字内容]"
    except ImportError:
        return "[需要安装 PyMuPDF]"
    except Exception as e:
        return f"[PDF解析失败: {e}]"


def image_to_pdf(image_path: Path, pdf_path: Path) -> bool:
    """将图片转换为 PDF"""
    try:
        import fitz
        # 用 PyMuPDF 转换
        img_doc = fitz.open(str(image_path))
        pdf_bytes = img_doc.convert_to_pdf()
        img_doc.close()
        with open(str(pdf_path), 'wb') as f:
            f.write(pdf_bytes)
        return True
    except Exception:
        pass
    try:
        from PIL import Image
        img = Image.open(str(image_path))
        if img.mode in ('RGBA', 'P'):
            img = img.convert('RGB')
        img.save(str(pdf_path), 'PDF')
        return True
    except Exception as e:
        print(f"[图片转PDF失败]: {e}")
        return False


def sanitize(name: str) -> str:
    name = re.sub(r'[\\/*?:"<>|]', '_', name)
    name = re.sub(r'\s+', '_', name.strip())
    return name[:80] or "unnamed"


def extract_info(text: str, orig_name: str) -> tuple[str, str]:
    """返回 (folder_name, file_name_no_ext)"""
    lines = [l.strip() for l in text.split('\n') if l.strip()]

    # ── 物料编码/料号（最高优先级）──
    codes = []
    for line in lines:
        # 格式1: 数字.数字.数字... 如 004.046.0064047
        codes.extend(re.findall(r'(?<![\d.])\d{1,3}(?:\.\d{2,7}){1,}\d*[A-Za-z]?(?![\d.])', line))
        # 格式2: 料号/编码关键字后面的内容
        m = re.search(
            r'(?:料号|物料编码|物料编号|零件号|Part\s*No|P/N|SKU|编码|编号)[\s:：]*([A-Za-z0-9.\-_]{3,30})',
            line, re.IGNORECASE)
        if m and m.group(1):
            codes.append(m.group(1))
        # 格式3: 字母+数字组合 MAT-001234
        codes.extend(re.findall(r'\b[A-Za-z]{2,5}[\-_]?\d{4,15}\b', line))

    seen, unique_codes = set(), []
    for c in codes:
        if c not in seen:
            seen.add(c)
            unique_codes.append(c)

    # ── 供应商/公司名 ──
    company_re = re.compile(
        r'([\u4e00-\u9fa5]{2,12}'
        r'(?:公司|集团|企业|工厂|厂|科技|实业|商贸|包装|弹簧|模具|电子|机械|制造|有限|股份|责任|合伙|贸易)'
        r'[\u4e00-\u9fa5]*)'
    )
    companies = []
    for line in lines[:20]:
        companies.extend(company_re.findall(line))

    # ── 日期 ──
    dates = []
    for line in lines:
        for m in re.finditer(r'(\d{4})[年\-/.](\d{1,2})[月\-/.](\d{1,2})', line):
            dates.append(f"{m.group(1)}{m.group(2).zfill(2)}{m.group(3).zfill(2)}")

    date    = dates[0]                   if dates        else datetime.now().strftime("%Y%m%d")
    code    = sanitize(unique_codes[0])  if unique_codes else ""
    company = sanitize(companies[0])     if companies    else ""

    title = ""
    for line in lines[:5]:
        if 4 <= len(line) <= 40:
            title = line
            break

    # 文件名：物料编码-日期（绝对优先）
    if code:
        fname = f"{code}-{date}"
    elif company:
        fname = f"{company}-{date}"
    elif title:
        fname = f"{sanitize(title)}-{date}"
    else:
        fname = f"{sanitize(orig_name.rsplit('.', 1)[0])}-{date}"

    # 文件夹名：供应商名称
    folder = company or code or sanitize(title) or sanitize(orig_name.rsplit('.', 1)[0])

    return folder, fname


# ──────────────────────────────────────────────
# 工具函数
# ──────────────────────────────────────────────
def _human_size(n: int) -> str:
    for u in ('B', 'KB', 'MB', 'GB'):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def list_files() -> list[dict]:
    result = []
    for folder in sorted(UPLOAD_DIR.iterdir()):
        if not folder.is_dir():
            continue
        for f in sorted(folder.iterdir()):
            if not f.is_file():
                continue
            st = f.stat()
            result.append({
                "folder":   folder.name,
                "filename": f.name,
                "size":     _human_size(st.st_size),
                "mtime":    datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "rel":      f"{folder.name}/{f.name}",
            })
    return result


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except:
        return "127.0.0.1"


# ──────────────────────────────────────────────
# 路由
# ──────────────────────────────────────────────
@app.route('/')
def index():
    ip = get_local_ip()
    return render_template('index.html', files=list_files(), local_ip=ip, port=PORT)


@app.route('/upload', methods=['POST'])
def upload():
    files = request.files.getlist('files')
    results = []

    for f in files:
        if not f or not f.filename:
            continue
        orig = f.filename
        ext  = Path(orig).suffix.lower()
        if ext not in ALLOWED_EXT:
            results.append({"orig": orig, "status": "error", "msg": "不支持的格式"})
            continue

        tmp = UPLOAD_DIR / f"_tmp_{uuid.uuid4().hex}{ext}"
        f.save(str(tmp))

        # OCR
        text = ocr_pdf(tmp) if ext == '.pdf' else ocr_image(tmp)

        # 命名
        folder_name, file_name = extract_info(text, orig)
        target_dir = UPLOAD_DIR / folder_name
        target_dir.mkdir(exist_ok=True)

        # 图片转 PDF
        if ext in ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.webp']:
            pdf_target = target_dir / f"{file_name}.pdf"
            c = 1
            while pdf_target.exists():
                pdf_target = target_dir / f"{file_name}_{c}.pdf"
                c += 1
            try:
                if image_to_pdf(tmp, pdf_target):
                    tmp.unlink(missing_ok=True)
                    target = pdf_target
                else:
                    target = target_dir / f"{file_name}{ext}"
                    c2 = 1
                    while target.exists():
                        target = target_dir / f"{file_name}_{c2}{ext}"
                        c2 += 1
                    shutil.move(str(tmp), str(target))
            except Exception as e:
                print(f"[转PDF失败] {e}")
                target = target_dir / f"{file_name}{ext}"
                shutil.move(str(tmp), str(target))
        else:
            target = target_dir / f"{file_name}{ext}"
            c = 1
            while target.exists():
                target = target_dir / f"{file_name}_{c}{ext}"
                c += 1
            shutil.move(str(tmp), str(target))

        results.append({
            "orig":        orig,
            "status":      "ok",
            "folder":      folder_name,
            "newname":     target.name,
            "ocr_preview": text[:200].replace('\n', ' '),
        })

    return jsonify(results)


@app.route('/download/<path:rel>')
def download(rel: str):
    target = (UPLOAD_DIR / rel).resolve()
    try:
        target.relative_to(UPLOAD_DIR.resolve())
    except ValueError:
        abort(403)
    if not target.is_file():
        abort(404)
    return send_file(str(target), as_attachment=True, download_name=target.name)


@app.route('/download_all')
def download_all():
    """打包所有文件为 ZIP 下载"""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.zip')
    tmp.close()
    with zipfile.ZipFile(tmp.name, 'w', zipfile.ZIP_DEFLATED) as zf:
        for folder in sorted(UPLOAD_DIR.iterdir()):
            if not folder.is_dir():
                continue
            for f in sorted(folder.iterdir()):
                if not f.is_file():
                    continue
                zf.write(str(f), f"{folder.name}/{f.name}")
    return send_file(
        tmp.name,
        as_attachment=True,
        download_name=f"归档文件_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip",
        mimetype='application/zip'
    )


@app.route('/delete_file', methods=['POST'])
def delete_file():
    rel = request.json.get('rel', '')
    target = (UPLOAD_DIR / rel).resolve()
    try:
        target.relative_to(UPLOAD_DIR.resolve())
    except ValueError:
        return jsonify(ok=False, msg="非法路径"), 400
    if target.is_file():
        target.unlink()
        if not any(target.parent.iterdir()):
            target.parent.rmdir()
        return jsonify(ok=True)
    return jsonify(ok=False, msg="文件不存在"), 404


@app.route('/delete_folder', methods=['POST'])
def delete_folder():
    name = request.json.get('folder', '')
    target = (UPLOAD_DIR / name).resolve()
    try:
        target.relative_to(UPLOAD_DIR.resolve())
    except ValueError:
        return jsonify(ok=False, msg="非法路径"), 400
    if target.is_dir():
        shutil.rmtree(str(target))
        return jsonify(ok=True)
    return jsonify(ok=False, msg="文件夹不存在"), 404


@app.route('/clear_all', methods=['POST'])
def clear_all():
    for item in UPLOAD_DIR.iterdir():
        if item.is_dir():
            shutil.rmtree(str(item))
        else:
            item.unlink()
    return jsonify(ok=True)


@app.route('/files_json')
def files_json():
    return jsonify(list_files())


PORT = int(os.getenv("PORT", 5000))

if __name__ == '__main__':
    ip = get_local_ip()
    print("=" * 50)
    print("  智能文件归档系统 - 本地版")
    print("=" * 50)
    print(f"  电脑访问: http://localhost:{PORT}")
    print(f"  手机访问: http://{ip}:{PORT}")
    print(f"  文件保存: {UPLOAD_DIR}")
    print("=" * 50)
    print("  关闭此窗口即停止服务")
    print("=" * 50)
    app.run(host='0.0.0.0', port=PORT, debug=False)
