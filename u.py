import os, glob
jpgs = sorted(glob.glob("/storage/emulated/0/Download/HOJA_*.jpg"))
objs, kids = [], []
for i, p in enumerate(jpgs):
 d = open(p, "rb").read()
 pid, cid, iid = 3+i*3, 4+i*3, 5+i*3
 kids.append(f"{pid} 0 R")
 s = b"q 600 0 0 540 0 0 cm /Im0 Do Q"
 objs.append((pid, f"<< /Type /Page /Parent 2 0 R /Resources << /XObject << /Im0 {iid} 0 R >> >> /MediaBox [0 0 600 540] /Contents {cid} 0 R >>".encode()))
 objs.append((cid, f"<< /Length {len(s)} >>\nstream\n".encode() + s + b"\nendstream"))
 objs.append((iid, f"<< /Type /XObject /Subtype /Image /Width 2400 /Height 2160 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(d)} >>\nstream\n".encode() + d + b"\nendstream"))
k_str = " ".join(kids)
all_o = [(1, b"<< /Type /Catalog /Pages 2 0 R >>"), (2, f"<< /Type /Pages /Kids [{k_str}] /Count {len(jpgs)} >>".encode())] + objs
out = bytearray(b"%PDF-1.4\n")
offs = {}
for oid, body in all_o:
 offs[oid] = len(out)
 out += f"{oid} 0 obj\n".encode() + body + b"\nendobj\n"
xref = len(out)
out += f"xref\n0 {len(all_o)+1}\n0000000000 65535 f \n".encode()
for oid, _ in all_o: out += f"{offs[oid]:010d} 00000 n \n".encode()
out += f"trailer\n<< /Size {len(all_o)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
pdf_p = "/storage/emulated/0/Download/NOTAS_11MB.pdf"
open(pdf_p, "wb").write(out)
print(f"LISTO: {pdf_p} ({len(out)/1e6:.2f} MB)")
