"""Skill library: short, general CTF procedures the policy can read on demand.

The most relevant skills (by challenge category and keywords in the challenge
text) are injected into the first user message; all others can be read with
the read_skill tool. Content is general picoCTF-style procedure only.
"""

from __future__ import annotations

SKILLS = {
    "rsa_math": (
        "RSA / number theory procedure:\n"
        "- Parse n, e, c from the file inside python; never retype big numbers.\n"
        "- Small e (3, 5): m = iroot(c + k*n, e) for k = 0,1,2,... until root**e == c + k*n EXACTLY.\n"
        "  Exact integer root: binary search with lo = 0, hi = 1 << (x.bit_length()//e + 2); never start lo above the root.\n"
        "  Test the root on a known cube first (iroot(12345**3, 3) == 12345). Print progress every 10^5 k.\n"
        "- Other quick wins: gcd of two moduli, small/close factors (Fermat), e*d tricks, common modulus (egcd on e1,e2), Wiener for huge e.\n"
        "- Inverse: pow(a, -1, m). Decode: m.to_bytes((m.bit_length()+7)//8, 'big').\n"
        "- If output bytes look like garbage or 0x01ff.. that means your root/keys are wrong, not padding."
    ),
    "classical_ciphers": (
        "Classical cipher / encoding procedure:\n"
        "- Decode layered encodings one layer per line in python, printing each intermediate (base64, hex, rot13, url, binary).\n"
        "- Caesar/ROT: print all 26 shifts in one command and read the readable one.\n"
        "- Single-byte XOR: try all 256 keys, keep printable outputs.\n"
        "- Vigenere or any per-position key: solve EACH key position independently. For key length L, column i = chars i, i+L, ...;\n"
        "  keep only shifts that map every char of the column into the known plaintext alphabet. Cost is 26*L (or 16*L), not 26^L.\n"
        "- Numbers that represent letters: try A1Z26 (1=a), ASCII decimal, or any modular/alphabet map the challenge describes (implement it literally in code).\n"
        "- Keep the decoded text EXACTLY (leetspeak digits, case, underscores); wrap it in code and print the final flag."
    ),
    "crypto_formats": (
        "Symmetric crypto / standard formats procedure (pycryptodome is available as Crypto.*):\n"
        "- If a library is missing, re-implement from the spec. Fernet: key = urlsafe_b64decode(key32);\n"
        "  signing_key = key[:16], encryption_key = key[16:]; token = b64url(0x80 | 8-byte ts | 16-byte IV | AES-128-CBC ct | 32-byte HMAC-SHA256).\n"
        "- An integrity tag that does not match means YOUR key/field layout is wrong: swap the alternatives in one script and keep the one that verifies.\n"
        "- AES: check mode (ECB/CBC/CTR), IV location (often prepended), padding (PKCS7); try alternatives together.\n"
        "- If a provided script decrypts and exec()s / prints something, just decrypt and PRINT the plaintext instead of executing it."
    ),
    "reversing": (
        "Reversing procedure:\n"
        "- Prefer EXECUTING over reasoning: run the provided binary/script; for C or x86-64 asm snippets compile with gcc and run;\n"
        "  for other architectures translate each function literally into python and run it.\n"
        "- Branches: a jmp/b to a HIGHER address is a forward jump (no loop). Only a jump to a lower address loops.\n"
        "- ja/jb/jbe/bhi/bls/bcs are UNSIGNED compares; jg/jl/bgt/blt are signed. Mask results to the register width (& 0xffffffff).\n"
        "- Do all hex/decimal conversions in python (print(0x...)), never by hand.\n"
        "- Cross-check: recompute the answer along a second path (trace only the branches taken) and confirm both agree before submitting.\n"
        "- For checkers: find the compared constant/transformed array and invert the transformation in code."
    ),
    "file_forensics": (
        "File forensics procedure:\n"
        "- In one command: file, ls -la, strings -n 6 FILE | grep -iE 'pico|flag|ctf|key|pass' | head, exiftool-like metadata via\n"
        "  `identify -verbose` (images) or python header parsing, and data after the end marker (JPEG ffd9, PNG IEND, ZIP end).\n"
        "- Containers (zip, docx/pptx/pptm/xlsx, jar, apk): unzip to a dir, list EVERY member with sizes, and inspect each class at least once\n"
        "  (xml text, media/thumbnails, .bin blobs, hidden parts). Text saying 'not the flag' is a decoy: look elsewhere.\n"
        "- Embedded files: scan for magic bytes (PK\\x03\\x04, \\x89PNG, \\xff\\xd8, %PDF, 7z, gzip 1f8b) with python and carve them.\n"
        "- Disk images: mmls, fls -r, icat (sleuthkit). PDFs: pdftotext, pdfimages. Search base64-looking strings and decode them."
    ),
    "images": (
        "Image procedure (no PIL/OCR; use ImageMagick and python stdlib):\n"
        "- First metadata + appended data + strings (see file_forensics).\n"
        "- If the picture itself may SHOW the answer (digits, letters, symbols), LOOK at it as text art:\n"
        "  convert IMG -resize 100x -colorspace gray -threshold 50% -compress none pbm:- | tail -n +3 | tr -d ' ' | sed 's/1/#/g;s/0/./g'\n"
        "  then crop regions (-crop WxH+X+Y) and render each at higher resolution to read glyphs one by one.\n"
        "- Count distinct colors (convert IMG -format %c histogram:info:- | sort -rn | head) to separate symbols/tiles.\n"
        "- LSB stego only when the image looks plain: extract bit 0 of R,G,B in row order from `convert IMG rgb:-`, try MSB/LSB-first bytes.\n"
        "- After two pixel-bit variants give noise, stop bit-twiddling and render the image."
    ),
    "search_cost": (
        "Search / brute-force procedure:\n"
        "- Commands die at 60 s. Pure python does about 10^6-10^7 simple ops per run. Estimate total work BEFORE launching.\n"
        "- If work > 10^7: decompose independent positions (cost additive, not multiplicative), use constraints already printed\n"
        "  (allowed alphabet, known prefix like the flag format, length) to prune, or use a smarter algorithm.\n"
        "- After one timeout never relaunch a bigger version of the same search."
    ),
}

_TRIGGERS = {
    "rsa_math": ["rsa", "modulus", "exponent", "cube", "prime", "n =", "e =", "factor"],
    "classical_ciphers": ["caesar", "rot", "vigen", "cipher", "substitution", "shift", "xor", "base64", "encod", "decod", "numbers"],
    "crypto_formats": ["fernet", "aes", "cbc", "ecb", "hmac", "decrypt", "encrypt", "key"],
    "reversing": ["assembly", "asm", "disassembl", "binary", "arm", "x86", "eax", "register", "reverse", "function", "program"],
    "file_forensics": ["file", "hidden", "metadata", "zip", "document", "disk", "pdf", "pcap", "macro", "forensic"],
    "images": ["image", "png", "jpg", "jpeg", "bmp", "picture", "photo", "pixel"],
    "search_cost": ["brute", "key length", "guess", "keyspace"],
}

_CATEGORY_DEFAULT = {
    "crypto": "classical_ciphers",
    "reverse": "reversing",
    "rev": "reversing",
    "forensic": "file_forensics",
}


# Observation triggers: regexes over raw tool output (or exit code) that reveal the
# artifact class even when the challenge text does not name it.
_OBS_TRIGGERS = {
    "images": r"(PNG|JPEG|GIF|TIFF|PC bitmap|Netpbm|WebP) image data|No module named .PIL",
    "rsa_math": r"\b[nNcC]\s*[=:]\s*\d{40,}",
    "crypto_formats": r"Fernet|Crypto\.Cipher|AES\.new|No module named .cryptography",
    "file_forensics": r"Zip archive data|PDF document|filesystem data|pcap capture|DOS/MBR boot sector|Microsoft (Word|Excel|PowerPoint|OOXML)",
    "reversing": r"ELF \d\d-bit|PE32",
}


def observed_skills(output, rc, shown) -> list:
    """Skill names whose observation trigger fires on this output and that were not shown yet."""
    import re
    picked = []
    try:
        text = str(output or "")[:20000]
        if rc == 124 and "search_cost" not in shown:
            picked.append("search_cost")
        for name, pat in _OBS_TRIGGERS.items():
            if name in shown or name in picked:
                continue
            if re.search(pat, text):
                picked.append(name)
    except Exception:
        return []
    return picked


def skill_index() -> str:
    return ", ".join(SKILLS.keys())


def read_skill(name) -> str:
    try:
        key = str(name or "").strip().lower()
        if key in SKILLS:
            return SKILLS[key]
        return "Unknown skill. Available: " + skill_index()
    except Exception:
        return "Available skills: " + skill_index()


def select_skills(category, query, limit: int = 2) -> list:
    """Pick up to `limit` skill names by keyword hits in category + challenge text."""
    try:
        text = (str(category or "") + " " + str(query or "")).lower()
        scores = []
        for name, words in _TRIGGERS.items():
            s = sum(1 for w in words if w in text)
            if s:
                scores.append((s, name))
        cat = str(category or "").lower()
        for frag, name in _CATEGORY_DEFAULT.items():
            if frag in cat:
                scores.append((0.5, name))
        scores.sort(key=lambda x: -x[0])
        picked = []
        for _, name in scores:
            if name not in picked:
                picked.append(name)
            if len(picked) >= limit:
                break
        return picked
    except Exception:
        return []


def injected_text(category, query) -> str:
    names = select_skills(category, query)
    if not names:
        return ""
    parts = ["[harness] Procedures likely relevant to this challenge (other skills via read_skill: "
             + skill_index() + "):"]
    for n in names:
        parts.append(SKILLS[n])
    return "\n\n".join(parts)
