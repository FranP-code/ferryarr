Recorded from the public MEGA API (`POST https://g.api.mega.co.nz/cs`) on 2026-12-10, trimmed to the fields the
plugin reads (`s`, `at`, `h`, `p`, `t`, `a`, `k`). The links are third-party public samples listed in
`tests/live/sample-links.json`; attributes stay encrypted and are decrypted with the key from the link.

- `file-g.json`: `[{"a":"g","p":"2wAmAbBA"}]` (MDCAT 2017 Reconduct.pdf, 1458626 bytes).
- `folder-f.json`: `[{"a":"f","c":1,"r":1,"ca":1}]` with `n=D1wjTIbB` (folder "MDCAT Past Papers", 5 PDFs).
- `file-enoent.json`, `folder-enoent.json`: the answers for a handle that doesn't exist (`[-9]` / `-9`).
- `megatools-*.txt`: megatools 1.11.5 output captured on Debian trixie (progress lines with the no-break space,
  and the ENOENT error).
