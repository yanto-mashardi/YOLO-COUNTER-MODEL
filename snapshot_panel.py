"""Local validation of incoming CCTV snapshots."""
import csv
import io
import json
import queue
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from PIL import Image, ImageTk

EXTENSIONS = {".jpg", ".jpeg", ".png"}
CLASSES = {2: "mobil", 3: "motor"}


def candidate_images(source):
    if source.is_file():
        return [source] if source.suffix.lower() in EXTENSIONS else []
    if source.is_dir():
        return sorted(p for p in source.rglob("*") if p.is_file() and p.suffix.lower() in EXTENSIONS)
    return []


def read_snapshot(path):
    before = path.stat()
    with Image.open(io.BytesIO(path.read_bytes())) as image:
        frame = image.convert("RGB")
    after = path.stat()
    fingerprint = (str(path), after.st_size, after.st_mtime_ns)
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("File still changing")
    return frame, fingerprint


class SnapshotPanel:
    def __init__(self, parent, root):
        self.root = root
        self.frame = ttk.Frame(parent, padding=8)
        parent.add(self.frame, text="SNAPSHOT")
        self.stop = threading.Event()
        self.worker = None
        self.updates = queue.Queue(maxsize=2)
        self.source = tk.StringVar()
        self.device = tk.StringVar(value="auto")
        self.confidence = tk.StringVar(value="0.35")
        self.size = tk.StringVar(value="640")
        self.follow = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="Pilih folder snapshot atau satu file gambar.")
        self.details = tk.StringVar(value="")
        controls = ttk.Frame(self.frame)
        controls.pack(fill="x")
        ttk.Label(controls, text="Folder / file gambar").pack(anchor="w")
        row = ttk.Frame(controls)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=self.source).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Folder", command=self.choose_folder).pack(side="left")
        ttk.Button(row, text="File", command=self.choose_file).pack(side="left")
        row = ttk.Frame(controls)
        row.pack(fill="x", pady=5)
        ttk.Label(row, text="Device").pack(side="left")
        ttk.Combobox(row, textvariable=self.device, values=("auto", "cpu", "0"), state="readonly", width=7).pack(side="left", padx=4)
        ttk.Label(row, text="Confidence").pack(side="left")
        ttk.Entry(row, textvariable=self.confidence, width=6).pack(side="left", padx=4)
        ttk.Label(row, text="Input size").pack(side="left")
        ttk.Combobox(row, textvariable=self.size, values=("320", "480", "640", "960"), state="readonly", width=6).pack(side="left", padx=4)
        ttk.Checkbutton(controls, text="Pantau gambar baru otomatis (folder)", variable=self.follow).pack(anchor="w")
        row = ttk.Frame(controls)
        row.pack(fill="x", pady=5)
        self.start_button = ttk.Button(row, text="Mulai YOLO11n", command=self.start)
        self.start_button.pack(side="left")
        ttk.Button(row, text="Stop", command=self.halt).pack(side="left", padx=5)
        ttk.Button(row, text="Buka hasil CSV", command=self.open_results).pack(side="left")
        ttk.Label(self.frame, textvariable=self.status, wraplength=700).pack(anchor="w")
        ttk.Label(self.frame, textvariable=self.details, wraplength=700).pack(anchor="w")
        images = ttk.Frame(self.frame)
        images.pack(fill="both", expand=True)
        self.original = self.image_column(images, "Gambar asli")
        self.annotated = self.image_column(images, "Hasil YOLO11n")
        self.csv_path = None
        self.frame.after(100, self.poll)

    def image_column(self, parent, title):
        column = ttk.Frame(parent)
        column.pack(side="left", fill="both", expand=True)
        ttk.Label(column, text=title).pack()
        label = ttk.Label(column, anchor="center")
        label.pack(fill="both", expand=True)
        return label

    def choose_folder(self):
        value = filedialog.askdirectory()
        if value:
            self.source.set(value)

    def choose_file(self):
        value = filedialog.askopenfilename(filetypes=[("Gambar", "*.jpeg *.jpg *.png")])
        if value:
            self.source.set(value)

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        source = Path(self.source.get().strip())
        try:
            if not self.source.get().strip() or not (source.is_dir() or (source.is_file() and source.suffix.lower() in EXTENSIONS)):
                raise ValueError("Pilih folder atau file gambar.")
            confidence = float(self.confidence.get())
            if not 0 < confidence <= 1:
                raise ValueError("Confidence harus > 0 dan <= 1.")
            size = int(self.size.get())
        except ValueError as exc:
            messagebox.showerror("Snapshot", str(exc))
            return
        while not self.updates.empty():
            self.updates.get_nowait()
        self.stop.clear()
        self.start_button.configure(state="disabled")
        self.status.set("Memuat YOLO11n...")
        self.details.set("")
        stamp = datetime.now(ZoneInfo("Asia/Jakarta")).strftime("%Y%m%d_%H%M%S_%f")
        self.csv_path = self.root / "snapshot_validation" / f"snapshot_{stamp}.csv"
        self.worker = threading.Thread(target=self.run, args=(source, self.device.get(), confidence, size, self.follow.get() and source.is_dir(), self.csv_path), daemon=True)
        self.worker.start()

    def emit(self, update):
        if update[0] != "done":
            while True:
                try:
                    self.updates.get_nowait()
                except queue.Empty:
                    break
        self.updates.put_nowait(update)

    def run(self, source, device, confidence, size, follow, csv_path):
        try:
            import torch
            from ultralytics import YOLO
            device = ("0" if torch.cuda.is_available() else "cpu") if device == "auto" else device
            model = YOLO("yolo11n.pt")
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            seen = set()
            processed = 0
            with csv_path.open("x", newline="", encoding="utf-8-sig") as stream:
                writer = csv.writer(stream)
                writer.writerow(["waktu_proses_wib", "file", "jumlah_mobil", "jumlah_motor", "deteksi_json"])
                stream.flush()
                while not self.stop.is_set():
                    for path in candidate_images(source):
                        if self.stop.is_set():
                            break
                        try:
                            stat = path.stat()
                            key = (str(path), stat.st_size, stat.st_mtime_ns)
                            if key in seen:
                                continue
                            frame, key = read_snapshot(path)
                            if key in seen:
                                continue
                        except (OSError, ValueError):
                            continue
                        result = model.predict(frame, classes=list(CLASSES), conf=confidence, imgsz=size, device=device, verbose=False)[0]
                        detections = []
                        counts = {"mobil": 0, "motor": 0}
                        for cls, conf, xy in zip(result.boxes.cls.tolist(), result.boxes.conf.tolist(), result.boxes.xyxy.tolist()):
                            name = CLASSES[int(cls)]
                            counts[name] += 1
                            detections.append({"kelas": name, "confidence": round(conf, 4), "xyxy": [round(x, 2) for x in xy]})
                        writer.writerow([datetime.now(ZoneInfo("Asia/Jakarta")).isoformat(), str(path), counts["mobil"], counts["motor"], json.dumps(detections)])
                        stream.flush()
                        seen.add(key)
                        processed += 1
                        annotated = Image.fromarray(result.plot()[..., ::-1])
                        self.emit(("image", frame, annotated, f"{device} | {processed} gambar diproses | Mobil {counts['mobil']} | Motor {counts['motor']}", path.name))
                    if not follow:
                        break
                    if processed == 0:
                        self.emit(("status", "Menunggu gambar JPEG/PNG yang dapat dibaca..."))
                    self.stop.wait(1)
            self.emit(("done", f"Selesai: {processed} gambar. CSV: {csv_path}"))
        except Exception as exc:
            self.emit(("done", f"Error snapshot: {exc}"))

    def poll(self):
        try:
            update = self.updates.get_nowait()
        except queue.Empty:
            update = None
        if update:
            if update[0] == "image":
                _, original, annotated, status, details = update
                for label, image in ((self.original, original), (self.annotated, annotated)):
                    image.thumbnail((max(100, self.frame.winfo_width() // 2 - 20), max(100, self.frame.winfo_height() - 190)))
                    photo = ImageTk.PhotoImage(image, master=label)
                    label.configure(image=photo)
                    label.image = photo
                self.status.set(status)
                self.details.set(f"{details} | {status}")
            else:
                self.status.set(update[1])
        if self.worker and not self.worker.is_alive():
            # The final frame may still be queued.
            self.start_button.configure(state="normal")
        self.frame.after(100, self.poll)

    def halt(self):
        self.stop.set()

    def open_results(self):
        if self.csv_path and self.csv_path.is_file():
            import os
            os.startfile(str(self.csv_path))
        else:
            messagebox.showinfo("Snapshot", "Belum ada hasil CSV.")
