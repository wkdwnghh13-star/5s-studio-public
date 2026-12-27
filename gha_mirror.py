#!/usr/bin/env python3
"""렌더 결과를 폰에서 바로 열 수 있는 공개 링크로 올린다 (Gofile, 익명 업로드).

stdout: {"ok": true, "page": "https://gofile.io/d/XXXX", "files": {...}}
아티팩트(비공개 저장소)만으로는 폰 브라우저에서 바로 재생이 안 되므로,
유튜브에 올릴 완성본·검수 시트를 한 번 더 올려 '바로 보기' 링크를 만든다.
"""
import json
import mimetypes
import os
import sys
import urllib.request
import uuid
from pathlib import Path

API = "https://api.gofile.io"
UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}


def _req(url, data=None, raw=None, ctype=None, headers=None):
    h = dict(UA)
    if headers:
        h.update(headers)
    body = None
    if raw is not None:
        body = raw
        if ctype:
            h["Content-Type"] = ctype
    elif data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=body, headers=h, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(r, timeout=900) as resp:
        return json.loads(resp.read().decode() or "{}")


def guest_token():
    try:
        j = _req(f"{API}/accounts", data={})
        if j.get("status") == "ok":
            return j["data"].get("token")
    except Exception as e:  # noqa: BLE001
        print("guest token 실패: %s" % e, file=sys.stderr)
    return None


def upload(path: Path, token=None):
    srv = _req(f"{API}/servers")["data"]["servers"][0]["name"]
    base = f"https://{srv}.gofile.io/contents/uploadfile"
    boundary = "----gofile" + uuid.uuid4().hex
    name = path.name
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n").encode()
    raw = head + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    j = _req(base, raw=raw, ctype=f"multipart/form-data; boundary={boundary};", headers=headers)
    if j.get("status") != "ok":
        raise RuntimeError("gofile upload 실패: %s" % str(j)[:300])
    return j["data"]


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "out")
    token = guest_token()
    files = {}
    page = None
    for name in ("final.mp4", "sheet.jpg", "cover.jpg"):
        p = out / name
        if not p.exists():
            continue
        try:
            d = upload(p, token)
            files[name] = {"page": d.get("downloadPage"), "size": d.get("size"),
                           "code": d.get("code"), "id": d.get("id")}
            page = page or d.get("downloadPage")
            print("업로드 %s (%.1f MB) → %s" % (name, p.stat().st_size / 1048576, d.get("downloadPage")),
                  file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            print("업로드 실패 %s: %s" % (name, e), file=sys.stderr)
    res = {"ok": bool(files), "page": page, "files": files}
    print(json.dumps(res, ensure_ascii=False))
    return 0 if files else 1


if __name__ == "__main__":
    sys.exit(main())
