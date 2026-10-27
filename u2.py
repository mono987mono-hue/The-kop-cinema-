import os, glob, hashlib, subprocess

w = os.path.expanduser("~/kop_pdf_imgs")
raw = [p for p in sorted(glob.glob(w+"/img_*.jpg")) if os.path.getsize(p) > 22000]
seen, imgs = set(), []
for p in raw:
 h = hashlib.md5(open(p, "rb").read()).hexdigest()
 if h not in seen:
  seen.add(h); imgs.append(p)

print("Total capturas reales sin mascaras:", len(imgs))
hojas = []
for i in range(0, len(imgs), 8):
 g = imgs[i:i+8]
 while len(g) < 8: g.append(g[-1])
 cmd = ["ffmpeg", "-y"]
 flt = []
 for k, p in enumerate(g):
  cmd += ["-i", p]
  flt.append(f"[{k}:v]scale=540:960:force_original_aspect_ratio=decrease,pad=540:960:(ow-iw)/2:(oh-ih)/2:black,setsar=1[v{k}]")
 v_in = "".join(f"[v{k}]" for k in range(8))
 flt.append(f"{v_in}xstack=inputs=8:layout=0_0|540_0|1080_0|1620_0|0_960|540_960|1080_960|1620_960,format=yuvj420p[out]")
 out_jpg = f"/storage/emulated/0/Download/FULL_{i//8+1:02d}.jpg"
 cmd += ["-filter_complex", ";".join(flt), "-map", "[out]", "-frames:v", "1", "-q:v", "5", out_jpg]
 subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
 if os.path.exists(out_jpg):
  hojas.append(out_jpg)
  print(f"Hoja {i//8+1:02d} completa (8/8 capturas)")

objs, kids = [], []
for i, p in enumerate(hojas):
 d = open(p, "rb").read()
 pid, cid, iid = 3+i*3, 4+i*3, 5+i*3
 kids.append(f"{pid} 0 R")
 s = b"q 540 0 0 480 0 0 cm /Im0 Do Q"
 objs.append((pid, f"<< /Type /Page /Parent 2 0 R /Resources << /XObject << /Im0 {iid} 0 R >> >> /MediaBox [0 0 540 480] /Contents {cid} 0 R >>".encode()))
 objs.append((cid, f"<< /Length {len(s)} >>\nstream\n".encode() + s + b"\nendstream"))
 objs.append((iid, f"<< /Type /XObject /Subtype /Image /Width 2160 /Height 1920 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(d)} >>\nstream\n".encode() + d + b"\nendstream"))

k_str = " ".join(kids)
all_o = [(1, b"<< /Type /Catalog /Pages 2 0 R >>"), (2, f"<< /Type /Pages /Kids [{k_str}] /Count {len(hojas)} >>".encode())] + objs
out = bytearray(b"%PDF-1.4\n")
offs = {}
for oid, body in all_o:
 offs[oid] = len(out)
 out += f"{oid} 0 obj\n".encode() + body + b"\nendobj\n"
xref = len(out)
out += f"xref\n0 {len(all_o)+1}\n0000000000 65535 f \n".encode()
for oid, _ in all_o: out += f"{offs[oid]:010d} 00000 n \n".encode()
out += f"trailer\n<< /Size {len(all_o)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
pdf_p = "/storage/emulated/0/Download/NOTAS_TODAS.pdf"
open(pdf_p, "wb").write(out)
print(f"LISTO SIN HUECOS NEGROS: {pdf_p} ({len(out)/1e6:.2f} MB)")
