from flask import Flask, request, jsonify, render_template, send_file
import fitz  # PyMuPDF
from PIL import Image
import io, os, uuid, json, zipfile, tempfile, base64

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024  # 200MB max

SESSIONS = {}  # in-memory session store: session_id -> list of page data

# ── Target size: aim for under 100KB per page image ──────────────────────────
# We render at a DPI that gives sharp text, then compress PNG aggressively.
# Strategy: render at 150 DPI (sharp for A4 docs), then use PIL quantize + optimize.

RENDER_DPI   = 150   # rendering resolution — clear text
MAX_WIDTH    = 1240  # ~A4 at 150dpi; we cap width to control file size
PNG_COMPRESS = 9     # max PNG compression level


def render_page_to_png(page) -> bytes:
    """Render a single PDF page to a compressed PNG under ~100KB."""
    mat = fitz.Matrix(RENDER_DPI / 72, RENDER_DPI / 72)
    pix = page.get_pixmap(matrix=mat, alpha=False)

    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

    # Downscale if wider than MAX_WIDTH
    if img.width > MAX_WIDTH:
        ratio = MAX_WIDTH / img.width
        img = img.resize((MAX_WIDTH, int(img.height * ratio)), Image.LANCZOS)

    # Convert to palette (P mode) for dramatic PNG size reduction
    # Use 256 colors — sufficient for scanned documents / text
    img_p = img.quantize(colors=256, method=Image.Quantize.MEDIANCUT)

    buf = io.BytesIO()
    img_p.save(buf, format='PNG', optimize=True, compress_level=PNG_COMPRESS)
    raw = buf.getvalue()

    # If still over 100KB, try grayscale quantize
    if len(raw) > 100 * 1024:
        img_gray = img.convert('L')
        img_gp = img_gray.quantize(colors=128)
        buf2 = io.BytesIO()
        img_gp.save(buf2, format='PNG', optimize=True, compress_level=PNG_COMPRESS)
        raw2 = buf2.getvalue()
        if len(raw2) < len(raw):
            raw = raw2

    return raw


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
    Step 2: Given session_id + selected pages → render full-res PNGs + return
    base64 previews + file sizes so user can review/rename before downloading.
    """
    body = request.json
    session_id = body.get('session_id')
    selected_pages = body.get('pages')  # list of 0-based page indices

    session = SESSIONS.get(session_id)
    if not session:
        return jsonify({'error': 'Session expired. Please re-upload.'}), 400

    pdf_data  = session['pdf_data']
    pdf_name  = session['pdf_name']

    try:
        doc = fitz.open(stream=pdf_data, filetype='pdf')
        results = []

        for idx in selected_pages:
            page = doc[idx]
            png_bytes = render_page_to_png(page)

            b64 = base64.b64encode(png_bytes).decode()
            tmp_id = str(uuid.uuid4())
            tmp_path = os.path.join(tempfile.gettempdir(), f"{tmp_id}.png")
            with open(tmp_path, 'wb') as f:
                f.write(png_bytes)

            results.append({
                'page_index': idx,
                'page_label': idx + 1,
                'tmp_id': tmp_id,
                'size_bytes': len(png_bytes),
                'preview_b64': b64,
                'default_name': f"{pdf_name}_page{idx + 1}",
            })

        doc.close()

        # Store processed result tmp_ids in session for download
        session['processed'] = results
        return jsonify({'results': results, 'pdf_name': pdf_name})

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/download-all', methods=['POST'])
def download_all():
    """
    Step 3: Zip all processed images into a folder named after the PDF,
    using the user-supplied filenames.
    """
    body = request.json
    folder_name = body.get('folder_name', 'output')
    files = body.get('files', [])  # [{tmp_id, filename}, ...]

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for item in files:
            tmp_path = os.path.join(tempfile.gettempdir(), f"{item['tmp_id']}.png")
            name = item['filename'].strip() or item.get('default_name', 'page')
            if not name.lower().endswith('.png'):
                name += '.png'
            if os.path.exists(tmp_path):
                zf.write(tmp_path, arcname=f"{folder_name}/{name}")

    zip_buf.seek(0)
    return send_file(
        zip_buf,
        as_attachment=True,
        download_name=f"{folder_name}.zip",
        mimetype='application/zip'
    )


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
