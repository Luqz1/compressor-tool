# PageSlice — PDF to Image Tool

Internal web tool for the Admin Department.
Converts PDF pages into compressed PNG images (target: under 100KB per page),
with page selection, image preview, renaming, and folder download.

---

## Requirements

- Windows Server with **Docker Desktop** installed
- Docker Desktop: https://www.docker.com/products/docker-desktop/

---

## Setup (One Time Only)

1. Copy `compressor-tool` folder to the server, e.g. `C:\tools\compressor-tool`

2. Open PowerShell in that folder:
   ```
   cd C:\tools\compressor-tool
   docker-compose up -d --build
   ```

3. Done. Tool is live.

---

## Access

- Same machine: http://localhost:5000
- LAN access:   http://<SERVER-IP>:5000  (run `ipconfig` to find IP)

---

## User Workflow

1. **Upload PDF** — drag & drop or click to browse
2. **Select pages** — process all, or pick specific pages
3. **Review images** — click any image to preview full size
4. **Rename** — give each image a meaningful document name
5. **Set folder name** — defaults to the PDF filename
6. **Save All Images** — downloads a ZIP containing a folder with all named PNGs

---

## Technical Notes

- PNG output, 150 DPI render, palette-quantized for small file size
- Target: under 100KB per page
- Files are processed in memory — nothing permanently stored on server
- Max upload: 200MB PDF

---

## Manage the Service

```
# Start
docker-compose up -d

# Stop
docker-compose down

# View logs
docker logs pageslice

# Rebuild after updates
docker-compose up -d --build
```

---

## Firewall (if other PCs can't connect)

Allow port 5000 in Windows Firewall:
Control Panel → Windows Firewall → Advanced Settings → Inbound Rules → New Rule → Port → TCP 5000
