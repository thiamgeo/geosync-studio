"""Pure-Python Cloudflare Pages Direct Upload deployer (100% free 24/7 static hosting)."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import mimetypes
import re
import struct
import time
from pathlib import Path
from typing import Callable

_logger = logging.getLogger(__name__)

import requests

try:  # Optional C-speed BLAKE3 if present in environment
    import blake3 as _native_blake3  # type: ignore[import-not-found]
except Exception:
    _native_blake3 = None

try:  # Vectorized uint32 BLAKE3 via bundled NumPy (>200x faster than pure Python loop)
    import numpy as _np
except Exception:
    _np = None

from .models import CloudflareDeployResult

CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4"
CF_MAX_FILE_BYTES = 25 * 1024 * 1024  # 25 MiB per file on Cloudflare Pages
CF_BATCH_MAX_BYTES = 15 * 1024 * 1024
CF_BATCH_MAX_FILES = 100

# --- Pure-Python BLAKE3 (stdlib-only, verified for arbitrary byte lengths) ---
_B3_IV = (
    0x6A09E667,
    0xBB67AE85,
    0x3C6EF372,
    0xA54FF53A,
    0x510E527F,
    0x9B05688C,
    0x1F83D9AB,
    0x5BE0CD19,
)
_B3_MSG_PERM = (2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8)
_B3_CHUNK_LEN = 1024
_B3_BLOCK_LEN = 64
_B3_CHUNK_START = 1
_B3_CHUNK_END = 2
_B3_PARENT = 4
_B3_ROOT = 8


def _rotr32(x: int, n: int) -> int:
    return ((x >> n) | (x << (32 - n))) & 0xFFFFFFFF


def _b3_g(state: list[int], a: int, b: int, c: int, d: int, mx: int, my: int) -> None:
    state[a] = (state[a] + state[b] + mx) & 0xFFFFFFFF
    state[d] = _rotr32(state[d] ^ state[a], 16)
    state[c] = (state[c] + state[d]) & 0xFFFFFFFF
    state[b] = _rotr32(state[b] ^ state[c], 12)
    state[a] = (state[a] + state[b] + my) & 0xFFFFFFFF
    state[d] = _rotr32(state[d] ^ state[a], 8)
    state[c] = (state[c] + state[d]) & 0xFFFFFFFF
    state[b] = _rotr32(state[b] ^ state[c], 7)


def _b3_compress(
    cv: list[int],
    block_words: list[int],
    counter: int,
    block_len: int,
    flags: int,
) -> list[int]:
    state = [
        cv[0], cv[1], cv[2], cv[3],
        cv[4], cv[5], cv[6], cv[7],
        _B3_IV[0], _B3_IV[1], _B3_IV[2], _B3_IV[3],
        counter & 0xFFFFFFFF,
        (counter >> 32) & 0xFFFFFFFF,
        block_len,
        flags,
    ]
    m = list(block_words)
    for round_idx in range(7):
        _b3_g(state, 0, 4, 8, 12, m[0], m[1])
        _b3_g(state, 1, 5, 9, 13, m[2], m[3])
        _b3_g(state, 2, 6, 10, 14, m[4], m[5])
        _b3_g(state, 3, 7, 11, 15, m[6], m[7])
        _b3_g(state, 0, 5, 10, 15, m[8], m[9])
        _b3_g(state, 1, 6, 11, 12, m[10], m[11])
        _b3_g(state, 2, 7, 8, 13, m[12], m[13])
        _b3_g(state, 3, 4, 9, 14, m[14], m[15])
        if round_idx < 6:
            m = [m[p] for p in _B3_MSG_PERM]

    for i in range(8):
        state[i] ^= state[i + 8]
        state[i + 8] ^= cv[i]
    return state


def _words_from_bytes(block: bytes) -> list[int]:
    padded = block.ljust(_B3_BLOCK_LEN, b"\x00")
    return list(struct.unpack("<16I", padded))


def _chunk_cv(chunk: bytes, chunk_index: int, make_root: bool = False) -> list[int]:
    cv = list(_B3_IV)
    if not chunk:
        flags = _B3_CHUNK_START | _B3_CHUNK_END | (_B3_ROOT if make_root else 0)
        return _b3_compress(cv, [0] * 16, chunk_index, 0, flags)[:8]

    num_blocks = (len(chunk) + _B3_BLOCK_LEN - 1) // _B3_BLOCK_LEN
    for blk_idx in range(num_blocks):
        start = blk_idx * _B3_BLOCK_LEN
        blk = chunk[start : start + _B3_BLOCK_LEN]
        flags = 0
        if blk_idx == 0:
            flags |= _B3_CHUNK_START
        if blk_idx == num_blocks - 1:
            flags |= _B3_CHUNK_END
            if make_root:
                flags |= _B3_ROOT
        out = _b3_compress(cv, _words_from_bytes(blk), chunk_index, len(blk), flags)
        cv = out[:8]
    return cv


def _parent_cv(left: list[int], right: list[int], make_root: bool = False) -> list[int]:
    flags = _B3_PARENT | (_B3_ROOT if make_root else 0)
    return _b3_compress(list(_B3_IV), left + right, 0, _B3_BLOCK_LEN, flags)[:8]


def _blake3_hash_py(data: bytes) -> bytes:
    """Compute a standard 32-byte BLAKE3 digest in pure Python."""
    if len(data) <= _B3_CHUNK_LEN:
        words = _chunk_cv(data, 0, make_root=True)
        return struct.pack("<8I", *words)

    cv_stack: list[list[int]] = []
    chunk_count = 0
    pos = 0
    total_len = len(data)

    while pos < total_len:
        chunk = data[pos : pos + _B3_CHUNK_LEN]
        pos += _B3_CHUNK_LEN
        new_cv = _chunk_cv(chunk, chunk_count, make_root=False)
        chunk_count += 1

        # Push and merge completed subtrees while the trailing chunk_count bit is 0
        # unless this is the final chunk, which merges at the end with ROOT on last merge.
        if pos < total_len:
            total_chunks = chunk_count
            while (total_chunks & 1) == 0:
                left = cv_stack.pop()
                new_cv = _parent_cv(left, new_cv, make_root=False)
                total_chunks >>= 1
        cv_stack.append(new_cv)

    while len(cv_stack) > 1:
        right = cv_stack.pop()
        left = cv_stack.pop()
        is_root = len(cv_stack) == 0
        cv_stack.append(_parent_cv(left, right, make_root=is_root))

    return struct.pack("<8I", *cv_stack[0])


def _blake3_hash_numpy(data: bytes) -> bytes:
    """Compute standard 32-byte BLAKE3 digest using vectorized uint32 NumPy compression."""
    np = _np
    total_len = len(data)
    if total_len <= _B3_CHUNK_LEN or np is None:
        return _blake3_hash_py(data)

    n_full_chunks = total_len // _B3_CHUNK_LEN
    tail_bytes = data[n_full_chunks * _B3_CHUNK_LEN :]
    n_total_chunks = n_full_chunks + (1 if tail_bytes else 0)

    iv_vec = np.array(_B3_IV, dtype=np.uint32)
    iv_4 = iv_vec[:4]
    perm = list(_B3_MSG_PERM)
    chunk_cvs: list[list[int]] = []

    mv = memoryview(data)
    batch_chunks = 4096  # 4 MiB per vectorized batch
    with np.errstate(over="ignore"):
        for start_idx in range(0, n_full_chunks, batch_chunks):
            cnt = min(batch_chunks, n_full_chunks - start_idx)
            buf = mv[start_idx * _B3_CHUNK_LEN : (start_idx + cnt) * _B3_CHUNK_LEN]
            blocks = np.frombuffer(buf, dtype="<u4").reshape(cnt, 16, 16)
            cv = np.broadcast_to(iv_vec, (cnt, 8)).copy()
            c_idx = np.arange(start_idx, start_idx + cnt, dtype=np.uint64)
            c_lo = (c_idx & np.uint64(0xFFFFFFFF)).astype(np.uint32)
            c_hi = ((c_idx >> np.uint64(32)) & np.uint64(0xFFFFFFFF)).astype(np.uint32)
            state = np.empty((cnt, 16), dtype=np.uint32)

            for blk_idx in range(16):
                flags = np.uint32(
                    (_B3_CHUNK_START if blk_idx == 0 else 0)
                    | (_B3_CHUNK_END if blk_idx == 15 else 0)
                )
                state[:, :8] = cv
                state[:, 8:12] = iv_4
                state[:, 12] = c_lo
                state[:, 13] = c_hi
                state[:, 14] = np.uint32(64)
                state[:, 15] = flags

                m = blocks[:, blk_idx, :]
                for round_idx in range(7):
                    for a, b, c, d, mx_i, my_i in (
                        (0, 4, 8, 12, 0, 1),
                        (1, 5, 9, 13, 2, 3),
                        (2, 6, 10, 14, 4, 5),
                        (3, 7, 11, 15, 6, 7),
                        (0, 5, 10, 15, 8, 9),
                        (1, 6, 11, 12, 10, 11),
                        (2, 7, 8, 13, 12, 13),
                        (3, 4, 9, 14, 14, 15),
                    ):
                        state[:, a] = state[:, a] + state[:, b] + m[:, mx_i]
                        x = state[:, d] ^ state[:, a]
                        state[:, d] = (x >> 16) | (x << 16)
                        state[:, c] = state[:, c] + state[:, d]
                        x = state[:, b] ^ state[:, c]
                        state[:, b] = (x >> 12) | (x << 20)
                        state[:, a] = state[:, a] + state[:, b] + m[:, my_i]
                        x = state[:, d] ^ state[:, a]
                        state[:, d] = (x >> 8) | (x << 24)
                        state[:, c] = state[:, c] + state[:, d]
                        x = state[:, b] ^ state[:, c]
                        state[:, b] = (x >> 7) | (x << 25)
                    if round_idx < 6:
                        m = m[:, perm]

                cv = state[:, :8] ^ state[:, 8:16]

            chunk_cvs.extend(cv.tolist())

    if tail_bytes:
        chunk_cvs.append(_chunk_cv(tail_bytes, n_full_chunks, make_root=False))

    cv_stack: list[list[int]] = []
    for idx, new_cv in enumerate(chunk_cvs, start=1):
        if idx < n_total_chunks:
            t_chunks = idx
            while (t_chunks & 1) == 0:
                left = cv_stack.pop()
                new_cv = _parent_cv(left, new_cv, make_root=False)
                t_chunks >>= 1
        cv_stack.append(new_cv)

    while len(cv_stack) > 1:
        right = cv_stack.pop()
        left = cv_stack.pop()
        is_root = len(cv_stack) == 0
        cv_stack.append(_parent_cv(left, right, make_root=is_root))

    return struct.pack("<8I", *cv_stack[0])


def blake3_hash(data: bytes) -> bytes:
    """Compute a standard 32-byte BLAKE3 digest (native / NumPy / pure-Python)."""
    if _native_blake3 is not None:
        return _native_blake3.blake3(data).digest()
    if _np is not None and len(data) >= 4096:
        return _blake3_hash_numpy(data)
    return _blake3_hash_py(data)


def compute_cf_asset_hash(content_bytes: bytes, extension: str) -> str:
    """Compute Cloudflare Pages 32-hex asset hash: blake3(base64(bytes) + ext)[:32]."""
    b64 = base64.b64encode(content_bytes)
    ext_clean = extension.lstrip(".").lower().encode("ascii", errors="ignore")
    digest_hex = blake3_hash(b64 + ext_clean).hex()
    return digest_hex[:32]


def sanitize_project_name(raw: str, fallback: str = "geosync-carte") -> str:
    """Sanitize a Cloudflare Pages project subdomain slug ([a-z0-9-], 3..58 chars)."""
    text = (raw or "").strip().lower()
    text = re.sub(r"[^a-z0-9-]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    if len(text) < 3:
        text = fallback
    return text[:58].rstrip("-") or fallback


class CloudflarePagesDeployer:
    """Deploys static WebGIS directories to Cloudflare Pages via Direct Upload API."""

    def __init__(
        self,
        api_token: str,
        account_id: str = "",
        timeout: int = 45,
        session: requests.Session | None = None,
    ) -> None:
        self.api_token = (api_token or "").strip()
        self.account_id = (account_id or "").strip()
        self.timeout = timeout
        self.session = session or requests.Session()

    def _auth_headers(self) -> dict[str, str]:
        if not self.api_token:
            raise ValueError("Token API Cloudflare requis.")
        return {"Authorization": f"Bearer {self.api_token}"}

    @staticmethod
    def _extract_error(resp: requests.Response) -> str:
        try:
            payload = resp.json()
            errs = payload.get("errors") or []
            if errs:
                return "; ".join(str(e.get("message") or e) for e in errs)
        except Exception as exc:
            _logger.debug("Cloudflare error response JSON parse skipped: %s", exc)
        return resp.text[:250] or f"HTTP {resp.status_code}"

    def detect_accounts(self) -> list[dict]:
        """List Cloudflare accounts accessible with the configured API token."""
        return self.list_accounts()

    def list_accounts(self) -> list[dict]:
        """List Cloudflare accounts accessible with the current API token."""
        resp = self.session.get(
            f"{CLOUDFLARE_API_BASE}/accounts",
            headers=self._auth_headers(),
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(f"Échec lecture comptes Cloudflare ({resp.status_code}) : {self._extract_error(resp)}")
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(f"Erreur API Cloudflare : {self._extract_error(resp)}")
        return list(data.get("result") or [])

    def test_credentials(self) -> tuple[bool, str, str]:
        """Verify API token and auto-detect Account ID if blank."""
        try:
            if not self.api_token:
                return False, "Token API Cloudflare manquant.", ""
            verify_resp = self.session.get(
                f"{CLOUDFLARE_API_BASE}/user/tokens/verify",
                headers=self._auth_headers(),
                timeout=self.timeout,
            )
            if verify_resp.status_code in (401, 403):
                return False, f"Token Cloudflare invalide ou expiré ({self._extract_error(verify_resp)}).", ""

            resolved_acc = self.account_id
            accounts: list[dict] = []
            if not resolved_acc:
                try:
                    accounts = self.list_accounts()
                except Exception:
                    accounts = []
                if not accounts:
                    return (
                        False,
                        "Token valide — collez votre Account ID (visible dans l'URL dash.cloudflare.com/<ID>) "
                        "ou ajoutez la permission 'Account Settings: Read'.",
                        "",
                    )
                resolved_acc = str(accounts[0].get("id") or "")
                self.account_id = resolved_acc

            if resolved_acc:
                # Quick Pages permission sanity check
                chk = self.session.get(
                    f"{CLOUDFLARE_API_BASE}/accounts/{resolved_acc}/pages/projects",
                    headers=self._auth_headers(),
                    timeout=self.timeout,
                )
                if chk.status_code in (401, 403):
                    return (
                        False,
                        "Le token n'a pas la permission 'Cloudflare Pages: Edit' sur ce compte.",
                        resolved_acc,
                    )
                if not chk.ok:
                    return (
                        False,
                        f"Account ID ou accès Pages invalide ({chk.status_code}) : {self._extract_error(chk)}",
                        resolved_acc,
                    )
                acc_name = next(
                    (a.get("name", "") for a in accounts if a.get("id") == resolved_acc),
                    f"{resolved_acc[:8]}…",
                )
                return True, f"Connecté ({acc_name}).", resolved_acc

            return False, "Account ID Cloudflare introuvable.", ""
        except Exception as exc:
            return False, f"Erreur connexion Cloudflare : {exc}", self.account_id

    def ensure_project(self, project_name: str) -> dict:
        """Return existing Cloudflare Pages project or create it (Direct Upload)."""
        if not self.account_id:
            _, msg, acc_id = self.test_credentials()
            if not acc_id:
                raise RuntimeError(msg)
        slug = sanitize_project_name(project_name)
        url = f"{CLOUDFLARE_API_BASE}/accounts/{self.account_id}/pages/projects/{slug}"
        resp = self.session.get(url, headers=self._auth_headers(), timeout=self.timeout)
        if resp.ok and resp.json().get("success"):
            return resp.json().get("result") or {"name": slug, "subdomain": f"{slug}.pages.dev"}

        if resp.status_code != 404:
            raise RuntimeError(
                f"Impossible de vérifier le projet Pages '{slug}' : {self._extract_error(resp)}"
            )

        create_url = f"{CLOUDFLARE_API_BASE}/accounts/{self.account_id}/pages/projects"
        create_resp = self.session.post(
            create_url,
            headers=self._auth_headers(),
            json={"name": slug, "production_branch": "main"},
            timeout=self.timeout,
        )
        if not create_resp.ok or not create_resp.json().get("success"):
            raise RuntimeError(
                f"Création du projet Pages '{slug}' refusée : {self._extract_error(create_resp)}"
            )
        return create_resp.json().get("result") or {"name": slug, "subdomain": f"{slug}.pages.dev"}

    @staticmethod
    def _asset_content_type(file_path: Path) -> str:
        suf = file_path.suffix.lower()
        if suf == ".gz":
            return "application/octet-stream"
        if suf == ".geojson":
            return "application/geo+json"
        ctype, _ = mimetypes.guess_type(str(file_path))
        return ctype or "application/octet-stream"

    @staticmethod
    def _load_hash_cache(cache_path: Path | None) -> dict[str, list]:
        if cache_path is None or not cache_path.is_file():
            return {}
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _save_hash_cache(cache_path: Path | None, cache: dict[str, list]) -> None:
        if cache_path is None:
            return
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache), encoding="utf-8")
        except Exception as exc:
            _logger.debug("Unable to persist BLAKE3 hash cache %s: %s", cache_path, exc)

    def deploy_directory(
        self,
        project_name: str,
        dist_dir: str | Path,
        on_progress: Callable[[int, str], None] | None = None,
        hash_cache_path: str | Path | None = None,
    ) -> CloudflareDeployResult:
        """Deploy a static directory to Cloudflare Pages Direct Upload and return its URL."""
        t0 = time.monotonic()
        root = Path(dist_dir)
        if not root.is_dir():
            raise FileNotFoundError(f"Dossier WebGIS introuvable : {root}")

        slug = sanitize_project_name(project_name)
        if on_progress:
            on_progress(10, f"Préparation du projet Cloudflare Pages '{slug}'...")

        project_info = self.ensure_project(slug)
        subdomain = str(project_info.get("subdomain") or f"{slug}.pages.dev")

        # 1. Collect & hash all static assets (reusing disk cache when size+mtime match; lazy base64)
        cache_file = Path(hash_cache_path) if hash_cache_path else None
        prev_cache = self._load_hash_cache(cache_file)
        new_cache: dict[str, list] = {}

        manifest: dict[str, str] = {}
        file_by_hash: dict[str, Path] = {}
        size_by_hash: dict[str, int] = {}
        for file_path in sorted(root.rglob("*")):
            if not file_path.is_file():
                continue
            st = file_path.stat()
            size = st.st_size
            mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))
            if size > CF_MAX_FILE_BYTES:
                raise ValueError(
                    f"Le fichier '{file_path.name}' ({size / (1024 * 1024):.1f} Mo) dépasse "
                    "la limite gratuite Cloudflare Pages (25 Mo par fichier). "
                    "Décochez cette couche à l'étape 2 ou utilisez l'Aperçu local (GeoServer) pour les très grosses couches."
                )
            rel_url = "/" + file_path.relative_to(root).as_posix()
            cached = prev_cache.get(rel_url)
            if (
                isinstance(cached, list)
                and len(cached) == 3
                and cached[0] == size
                and cached[1] == mtime_ns
                and isinstance(cached[2], str)
                and len(cached[2]) == 32
            ):
                asset_hash = cached[2]
            else:
                raw_bytes = file_path.read_bytes()
                ext = file_path.suffix.lstrip(".").lower()
                asset_hash = compute_cf_asset_hash(raw_bytes, ext)

            new_cache[rel_url] = [size, mtime_ns, asset_hash]
            manifest[rel_url] = asset_hash
            if asset_hash not in file_by_hash:
                file_by_hash[asset_hash] = file_path
                size_by_hash[asset_hash] = size

        self._save_hash_cache(cache_file, new_cache)

        if not manifest:
            raise ValueError("Le dossier WebGIS est vide : aucun fichier à déployer.")

        # 2. Obtain short-lived upload JWT
        if on_progress:
            on_progress(25, "Authentification d'envoi Cloudflare...")
        tok_resp = self.session.get(
            f"{CLOUDFLARE_API_BASE}/accounts/{self.account_id}/pages/projects/{slug}/upload-token",
            headers=self._auth_headers(),
            timeout=self.timeout,
        )
        if not tok_resp.ok or not tok_resp.json().get("success"):
            raise RuntimeError(
                f"Impossible d'obtenir le jeton d'upload : {self._extract_error(tok_resp)}"
            )
        upload_jwt = tok_resp.json()["result"]["jwt"]
        jwt_headers = {"Authorization": f"Bearer {upload_jwt}"}

        # 3. Check which asset hashes are actually missing on Cloudflare edge
        all_hashes = list(file_by_hash.keys())
        missing_hashes = set(all_hashes)
        chk_resp = self.session.post(
            f"{CLOUDFLARE_API_BASE}/pages/assets/check-missing",
            headers=jwt_headers,
            json={"hashes": all_hashes},
            timeout=self.timeout,
        )
        if chk_resp.ok and chk_resp.json().get("success"):
            missing_list = chk_resp.json().get("result")
            if isinstance(missing_list, list):
                missing_hashes = set(missing_list)

        # 4. Lazy-read + base64-encode ONLY missing files, batch, and upload in parallel when multi-batch
        ordered_missing = [h for h in all_hashes if h in missing_hashes]
        if on_progress:
            on_progress(50, f"Envoi de {len(ordered_missing)} fichier(s) modifié(s)...")

        batches: list[list[str]] = []
        cur_batch: list[str] = []
        cur_b64_bytes = 0
        for h in ordered_missing:
            est_b64 = ((size_by_hash.get(h, 0) + 2) // 3) * 4
            if cur_batch and (
                len(cur_batch) >= CF_BATCH_MAX_FILES
                or cur_b64_bytes + est_b64 > CF_BATCH_MAX_BYTES
            ):
                batches.append(cur_batch)
                cur_batch = []
                cur_b64_bytes = 0
            cur_batch.append(h)
            cur_b64_bytes += est_b64
        if cur_batch:
            batches.append(cur_batch)

        def _build_batch_items(hashes_slice: list[str]) -> list[dict]:
            items: list[dict] = []
            for asset_hash in hashes_slice:
                fp = file_by_hash[asset_hash]
                items.append(
                    {
                        "key": asset_hash,
                        "value": base64.b64encode(fp.read_bytes()).decode("ascii"),
                        "metadata": {"contentType": self._asset_content_type(fp)},
                        "base64": True,
                    }
                )
            return items

        if len(batches) == 1:
            self._upload_batch(jwt_headers, _build_batch_items(batches[0]))
        elif len(batches) > 1:
            can_parallel = type(self.session) is requests.Session
            if not can_parallel:
                for b_hashes in batches:
                    self._upload_batch(jwt_headers, _build_batch_items(b_hashes))
            else:
                def _worker_upload(b_hashes: list[str]) -> None:
                    with requests.Session() as worker_sess:
                        self._upload_batch(
                            jwt_headers,
                            _build_batch_items(b_hashes),
                            session_override=worker_sess,
                        )

                workers = min(3, len(batches))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(_worker_upload, b) for b in batches]
                    for fut in futures:
                        fut.result()

        # 5. Upsert all asset hashes
        if on_progress:
            on_progress(75, "Indexation des fichiers sur le réseau Cloudflare...")
        upsert_resp = self.session.post(
            f"{CLOUDFLARE_API_BASE}/pages/assets/upsert-hashes",
            headers=jwt_headers,
            json={"hashes": all_hashes},
            timeout=self.timeout,
        )
        if not upsert_resp.ok or not upsert_resp.json().get("success"):
            raise RuntimeError(
                f"Échec upsert-hashes Cloudflare : {self._extract_error(upsert_resp)}"
            )

        # 6. Create the deployment via multipart/form-data (files={'manifest': (None, json_str)})
        if on_progress:
            on_progress(90, "Publication finale du site WebGIS...")
        dep_resp = self.session.post(
            f"{CLOUDFLARE_API_BASE}/accounts/{self.account_id}/pages/projects/{slug}/deployments",
            headers=self._auth_headers(),
            files={"manifest": (None, json.dumps(manifest))},
            timeout=self.timeout,
        )
        if not dep_resp.ok or not dep_resp.json().get("success"):
            raise RuntimeError(
                f"Échec création déploiement Cloudflare : {self._extract_error(dep_resp)}"
            )

        res = dep_resp.json().get("result") or {}
        production_url = f"https://{subdomain}" if not subdomain.startswith("http") else subdomain
        deploy_url = str(res.get("url") or production_url)

        if on_progress:
            on_progress(100, f"En ligne : {production_url}")

        return CloudflareDeployResult(
            project_name=slug,
            deployment_id=str(res.get("id") or ""),
            url=deploy_url,
            production_url=production_url,
            files_uploaded=len(ordered_missing),
            files_total=len(manifest),
            elapsed_s=round(time.monotonic() - t0, 2),
        )

    def _upload_batch(
        self,
        jwt_headers: dict[str, str],
        batch: list[dict],
        session_override: requests.Session | None = None,
    ) -> None:
        sess = session_override or self.session
        resp = sess.post(
            f"{CLOUDFLARE_API_BASE}/pages/assets/upload",
            headers=jwt_headers,
            json=batch,
            timeout=max(self.timeout, 60),
        )
        if not resp.ok or not resp.json().get("success"):
            raise RuntimeError(f"Échec upload fichiers Cloudflare : {self._extract_error(resp)}")
