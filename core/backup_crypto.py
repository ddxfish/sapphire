# core/backup_crypto.py — framed AES-256-GCM encryption for backups.
#
# Zero-knowledge: the key is derived from the USER's password (scrypt), so a
# backup restores on any machine with the password and nothing else can read it.
# Framed so a 1 GB backup encrypts/decrypts in flat ~4 MB memory.
#
# FILE FORMAT (also implemented standalone in tools/decrypt_backup.py — keep in sync):
#   MAGIC (12 bytes) | header_len (4 BE) | header_json (UTF-8) | frames...
#   header_json = {"v":1,"kdf":"scrypt","n":N,"r":R,"p":P,"salt":hex,"chunk":C}
#   frame       = ct_len (4 BE) | nonce (12) | ciphertext(+16B tag)
#   ct_len == 0 => EOF marker (guards against silent truncation)
#   AAD per frame = frame_index as 8-byte BE (prevents reorder/duplication)
import io
import json
import os
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"SAPPHIREBAK\x01"      # 12 bytes (11 + version byte 0x01)
_N, _R, _P = 2 ** 14, 8, 1      # scrypt params (~16 MB work)
CHUNK = 4 * 1024 * 1024         # 4 MB plaintext frames


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(password.encode("utf-8"))


def _encrypt(fin, fout, password: str):
    """The format, stream to stream: files below, bytes in seal_bytes."""
    salt = os.urandom(16)
    aes = AESGCM(_derive(password, salt, _N, _R, _P))
    header = json.dumps({"v": 1, "kdf": "scrypt", "n": _N, "r": _R, "p": _P,
                         "salt": salt.hex(), "chunk": CHUNK}).encode("utf-8")
    fout.write(MAGIC)
    fout.write(struct.pack(">I", len(header)))
    fout.write(header)
    i = 0
    while True:
        chunk = fin.read(CHUNK)
        if not chunk:
            break
        nonce = os.urandom(12)
        ct = aes.encrypt(nonce, chunk, struct.pack(">Q", i))
        fout.write(struct.pack(">I", len(ct)))
        fout.write(nonce)
        fout.write(ct)
        i += 1
    fout.write(struct.pack(">I", 0))   # EOF marker


def _decrypt(fin, fout, password: str):
    if fin.read(len(MAGIC)) != MAGIC:
        raise ValueError("Not a Sapphire encrypted backup (bad magic header)")
    try:
        hlen = struct.unpack(">I", fin.read(4))[0]
        hdr = json.loads(fin.read(hlen).decode("utf-8"))
        aes = AESGCM(_derive(password, bytes.fromhex(hdr["salt"]), hdr["n"], hdr["r"], hdr["p"]))
    except (struct.error, ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
        raise ValueError(f"Corrupt or unsupported backup header: {e}")
    i = 0
    while True:
        lenb = fin.read(4)
        if len(lenb) < 4:
            raise ValueError("Truncated backup (missing EOF marker)")
        n = struct.unpack(">I", lenb)[0]
        if n == 0:
            break
        nonce = fin.read(12)
        ct = fin.read(n)
        if len(nonce) < 12 or len(ct) < n:
            raise ValueError("Truncated backup (incomplete frame)")
        try:
            fout.write(aes.decrypt(nonce, ct, struct.pack(">Q", i)))
        except InvalidTag:
            raise ValueError("Wrong password or corrupted backup")
        i += 1


def encrypt_file(src_path, dst_path, password: str):
    """Encrypt src_path → dst_path with a scrypt(password)-derived AES-256-GCM key."""
    with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
        _encrypt(fin, fout, password)


def decrypt_file(src_path, dst_path, password: str):
    """Decrypt src_path → dst_path. Raises ValueError on wrong password / tamper /
    truncation (the GCM tag + EOF marker make all three loud, not silent)."""
    with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
        _decrypt(fin, fout, password)


def seal_bytes(data: bytes, password: str) -> bytes:
    """The same format for something small that must never touch the disk in
    the clear (the keys download). Opened again before it is handed back: a
    blob that does not give the same bytes back raises, so nobody holds a
    sealed file that cannot be opened. tools/decrypt_backup.py opens it too."""
    if not password:
        raise ValueError("A passphrase is needed to seal")
    out = io.BytesIO()
    _encrypt(io.BytesIO(data), out, password)
    blob = out.getvalue()
    if open_bytes(blob, password) != data:
        raise ValueError("Encryption failed: the sealed copy did not open to the same bytes")
    return blob


def open_bytes(blob: bytes, password: str) -> bytes:
    """What seal_bytes sealed. ValueError on a wrong passphrase, damage or
    truncation, as decrypt_file."""
    out = io.BytesIO()
    _decrypt(io.BytesIO(blob), out, password)
    return out.getvalue()


def is_encrypted_backup(path) -> bool:
    """Cheap magic check — does this file look like a Sapphire encrypted backup?"""
    try:
        with open(path, "rb") as f:
            return f.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def verify_ciphertext(path):
    """Prove a blob is ciphertext BEFORE it leaves the machine. Three checks,
    most direct first: (1) it must NOT open as a tar archive — if tar can read
    it, plaintext was about to ship; (2) it must carry the SAPPHIREBAK magic;
    (3) it must be non-empty. Returns an error string, or None. (Lived in the
    Remembrance plugin until 2026-10-06; core-owned now so every shipper runs
    the same verify.)"""
    import tarfile
    from pathlib import Path
    path = Path(path)
    try:
        if path.stat().st_size == 0:
            return "Encrypted blob is empty"
    except OSError as e:
        return f"Encrypted blob unreadable ({e})"
    try:
        with tarfile.open(path, "r:*"):
            pass
        return "Backup is readable as plaintext — encryption did not happen"
    except (tarfile.TarError, OSError, EOFError):
        pass   # unreadable as an archive — exactly what ciphertext looks like
    if not is_encrypted_backup(path):
        return "Encrypted blob failed verification (bad header)"
    return None


def seal(src_path, dst_path, password: str):
    """encrypt_file + verify_ciphertext as ONE step (GATE 1). A failed verify
    unlinks dst and raises ValueError, so no caller can hold an unverified
    blob. Returns dst_path."""
    from pathlib import Path
    if not password:
        raise ValueError("Backup password not set")
    dst = Path(dst_path)
    # Written under another name and given its own only once it is whole, verified and on the disk: a
    # kill or a power cut in the middle used to leave a cut-off file under the backup's real name,
    # listed and rotated as if it were one.
    tmp = dst.with_name(dst.name + '.partial')
    try:
        encrypt_file(src_path, tmp, password)
        err = verify_ciphertext(tmp)
        if not err:
            try:
                with open(tmp, 'r+b') as f:
                    os.fsync(f.fileno())
            except OSError:
                pass
            from core.fs_utils import replace_with_retry
            replace_with_retry(tmp, dst, attempts=20, delay=0.25)   # Windows: a scanner may have the new file open
    except Exception as e:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"Encryption failed: {e}")
    if err:
        tmp.unlink(missing_ok=True)
        raise ValueError(err)
    return dst
