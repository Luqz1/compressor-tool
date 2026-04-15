from flask import Flask, request, jsonify, render_template, send_file
import fitz  # PyMuPDF
from PIL import Image
import io, os, uuid, tempfile, base64

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024  # 200MB max

SESSIONS = {}  # in-memory session store: session_id -> session data

# ── Target size: aim for under 70KB per page image ───────────────────────────
# Strategy: render at 150 DPI, then use JPEG with iterative quality reduction
# (same approach WhatsApp uses) until the file fits under 70KB.

RENDER_DPI = 150   # rendering resolution — clear text
MAX_WIDTH  = 1240  # ~A4 at 150dpi; cap width to control file size


def render_page_to_jpeg(page, target_kb=70) -> bytes:
    """
    Render a single PDF page to a JPEG under target_kb in size.
    Uses iterative quality reduction (like WhatsApp) — starts at quality 85
    and steps down until the file fits. Falls back to a slight resolution
    reduction if quality alone isn't enough.
    """
    mat = fitz.Matrix(RENDER_DPI / 72, RENDER_DPI / 72)
    pix = page.get_pixmap(matrix=mat, alpha=False)

    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

    # Downscale if wider than MAX_WIDTH
    if img.width > MAX_WIDTH:
        ratio = MAX_WIDTH / img.width
        img = img.resize((MAX_WIDTH, int(img.height * ratio)), Image.LANCZOS)

    target_bytes = target_kb * 1024
    quality = 85  # start high — looks great, still compresses well

    for _ in range(10):  # max 10 quality steps
        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=quality, optimize=True)
        raw = buf.getvalue()
        if len(raw) <= target_bytes:
            return raw
        # Reduce quality ~15% each step (85 → 72 → 61 → 52 → ...)
        quality = max(10, int(quality * 0.85))

    # Last resort: shrink resolution slightly to force it under the limit
    scale = (target_bytes / len(raw)) ** 0.5
    new_w = int(img.width * scale)
    new_h = int(img.height * scale)
    img = img.resize((new_w, new_h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format='JPEG', quality=quality, optimize=True)
    return buf.getvalue()


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/preview', methods=['POST'])
def preview():
    """
    Step 1: Upload PDF → return page count + low-res thumbnails for page selection.
    Does NOT do full processing yet.
    """
    file = request.files.get('pdf')
    if not file or not file.filename.lower().endswith('.pdf'):
        return jsonify({'error': 'Please upload a PDF file.'}), 400

    pdf_data = file.read()
    pdf_name = os.path.splitext(file.filename)[0]  # filename without extension

    try:
        doc = fitz.open(stream=pdf_data, filetype='pdf')
        page_count = len(doc)

        thumbnails = []
        for i in range(page_count):
            page = doc[i]
            # Small thumbnail: 96 DPI
            mat = fitz.Matrix(96 / 72, 96 / 72)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            # Cap thumb width at 200px
            if img.width > 200:
                r = 200 / img.width
                img = img.resize((200, int(img.height * r)), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format='JPEG', quality=60)
            b64 = base64.b64encode(buf.getvalue()).decode()
            thumbnails.append(b64)

        doc.close()

        session_id = str(uuid.uuid4())
        SESSIONS[session_id] = {
            'pdf_data': pdf_data,
            'pdf_name': pdf_name,
            'page_count': page_count,
        }

        return jsonify({
            'session_id': session_id,
            'pdf_name': pdf_name,
            'page_count': page_count,
            'thumbnails': thumbnails,
        })

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/process', methods=['POST'])
def process():
    """
    Step 2: Given session_id + selected pages → render full-res JPEGs + return
    base64 previews + file sizes so user can review/rename before downloading.
    """
    body = request.json
    session_id = body.get('session_id')
    selected_pages = body.get('pages')  # list of 0-based page indices

    session = SESSIONS.get(session_id)
    if not session:
        return jsonify({'error': 'Session expired. Please re-upload.'}), 400

    pdf_data = session['pdf_data']
    pdf_name = session['pdf_name']

    try:
        doc = fitz.open(stream=pdf_data, filetype='pdf')
        results = []

        for idx in selected_pages:
            page = doc[idx]
            jpeg_bytes = render_page_to_jpeg(page)

            b64 = base64.b64encode(jpeg_bytes).decode()
            tmp_id = str(uuid.uuid4())
            tmp_path = os.path.join(tempfile.gettempdir(), f"{tmp_id}.jpg")
            with open(tmp_path, 'wb') as f:
                f.write(jpeg_bytes)

            results.append({
                'page_index': idx,
                'page_label': idx + 1,
                'tmp_id': tmp_id,
                'size_bytes': len(jpeg_bytes),
                'preview_b64': b64,
                'default_name': f"{pdf_name}_page{idx + 1}",
            })

        doc.close()

        session['processed'] = results
        return jsonify({'results': results, 'pdf_name': pdf_name})

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/save-edit', methods=['POST'])
def save_edit():
    """
    Receives a base64-encoded edited image (from canvas after crop/rotate),
    re-compresses it to under 70KB, saves it back to the tmp file,
    and returns the updated base64 + new file size.
    The tmp_id stays the same so the frontend doesn't need to remap anything.
    """
    body = request.json
    tmp_id   = body.get('tmp_id', '')
    b64_data = body.get('image_b64', '')  # data URL or raw base64

    # Safety check
    if not all(c in '0123456789abcdef-' for c in tmp_id):
        return jsonify({'error': 'Invalid file ID.'}), 400

    # Strip data URL prefix if present
    if ',' in b64_data:
        b64_data = b64_data.split(',', 1)[1]

    try:
        raw = base64.b64decode(b64_data)
        img = Image.open(io.BytesIO(raw)).convert('RGB')

        # Re-compress to under 70KB
        target_bytes = 70 * 1024
        quality = 85
        result_bytes = None

        for _ in range(10):
            buf = io.BytesIO()
            img.save(buf, format='JPEG', quality=quality, optimize=True)
            result_bytes = buf.getvalue()
            if len(result_bytes) <= target_bytes:
                break
            quality = max(10, int(quality * 0.85))

        if len(result_bytes) > target_bytes:
            scale = (target_bytes / len(result_bytes)) ** 0.5
            img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format='JPEG', quality=quality, optimize=True)
            result_bytes = buf.getvalue()

        # Overwrite the tmp file with the edited version
        tmp_path = os.path.join(tempfile.gettempdir(), f"{tmp_id}.jpg")
        with open(tmp_path, 'wb') as f:
            f.write(result_bytes)

        new_b64 = base64.b64encode(result_bytes).decode()
        return jsonify({
            'preview_b64': new_b64,
            'size_bytes': len(result_bytes),
        })

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/download-file/<tmp_id>', methods=['GET'])
def download_file(tmp_id):
    """
    Download a single processed JPEG by its tmp_id.
    The frontend calls this once per file — no ZIP, no extracting.
    Pass ?filename=your_name.jpg to control the saved filename.
    """
    # Safety check — tmp_id must be a plain UUID, no path traversal
    if not all(c in '0123456789abcdef-' for c in tmp_id):
        return jsonify({'error': 'Invalid file ID.'}), 400

    tmp_path = os.path.join(tempfile.gettempdir(), f"{tmp_id}.jpg")
    if not os.path.exists(tmp_path):
        return jsonify({'error': 'File not found or session expired.'}), 404

    filename = request.args.get('filename', tmp_id)
    if not filename.lower().endswith('.jpg'):
        filename += '.jpg'

    return send_file(
        tmp_path,
        as_attachment=True,
        download_name=filename,
        mimetype='image/jpeg'
    )


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)