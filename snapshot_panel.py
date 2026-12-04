"""Local validation of incoming CCTV snapshots."""
import csv
import hashlib
import io
import json
import queue
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from PIL import Image, ImageTk, ImageDraw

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
    data = path.read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        frame = image.convert("RGB")
    after = path.stat()
    fingerprint = (str(path), after.st_size, after.st_mtime_ns)
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("File still changing")
    return frame, fingerprint, hashlib.sha256(data).hexdigest()


def annotate_snapshot(original, detections):
    annotated = original.copy()
    draw = ImageDraw.Draw(annotated)
    for detection in detections:
        x1, y1, x2, y2 = detection["xyxy"]
        color = "#00ffff" if detection["kelas"] == "motor" else "#ffdd00"
        draw.rectangle((x1, y1, x2, y2), outline=color, width=3)
        draw.text((x1, max(0, y1 - 15)), f"{detection['kelas']} {detection['confidence']:.2f}", fill=color, stroke_width=1, stroke_fill="black")
    return annotated


class SnapshotPanel:
    def __init__(self, parent, root, models):
        self.root = root
        self.models = tuple(models)
        self.frame = ttk.Frame(parent, padding=8)
        parent.add(self.frame, text="SNAPSHOT")
        self.stop = threading.Event()
        self.worker = None
        self.updates = queue.Queue()
        self.history = []
        self.index = -1
        self.auto_preview = True
        self.navigation = tk.StringVar(value="0 / 0")
        self.totals = tk.StringVar(value="Total deteksi gambar: Mobil 0 | Motor 0")
        self.source = tk.StringVar()
        self.output = tk.StringVar(value=str(self.root / "snapshot_validation"))
        self.device = tk.StringVar(value="auto")
        self.model = tk.StringVar(value="yolo11n.pt")
        self.confidence = tk.StringVar(value="0.35")
        self.size = tk.StringVar(value="640")
        self.follow = tk.BooleanVar(value=True)
        self.save_images = tk.BooleanVar(value=False)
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
        ttk.Label(controls, text="Folder penyimpanan hasil CSV dan gambar").pack(anchor="w")
        row = ttk.Frame(controls)
        row.pack(fill="x")
        self.output_entry = ttk.Entry(row, textvariable=self.output)
        self.output_entry.pack(side="left", fill="x", expand=True)
        self.output_button = ttk.Button(row, text="Pilih folder hasil", command=self.choose_output)
        self.output_button.pack(side="left")
        row = ttk.Frame(controls)
        row.pack(fill="x", pady=5)
        ttk.Label(row, text="Model YOLO").pack(side="left")
        self.model_selector = ttk.Combobox(row, textvariable=self.model, values=self.models, state="readonly", width=13)
        self.model_selector.pack(side="left", padx=4)
        ttk.Label(row, text="Device").pack(side="left")
        ttk.Combobox(row, textvariable=self.device, values=("auto", "cpu", "0"), state="readonly", width=7).pack(side="left", padx=4)
        ttk.Label(row, text="Confidence").pack(side="left")
        ttk.Entry(row, textvariable=self.confidence, width=6).pack(side="left", padx=4)
        ttk.Label(row, text="Input size").pack(side="left")
        ttk.Combobox(row, textvariable=self.size, values=("320", "480", "640", "960"), state="readonly", width=6).pack(side="left", padx=4)
        ttk.Checkbutton(controls, text="Pantau gambar baru otomatis (folder)", variable=self.follow).pack(anchor="w")
        self.save_checkbox = ttk.Checkbutton(controls, text="Simpan gambar hasil deteksi", variable=self.save_images)
        self.save_checkbox.pack(anchor="w")
        row = ttk.Frame(controls)
        row.pack(fill="x", pady=5)
        self.start_button = ttk.Button(row, text="Mulai YOLO", command=self.start)
        self.start_button.pack(side="left")
        ttk.Button(row, text="Stop", command=self.halt).pack(side="left", padx=5)
        ttk.Button(row, text="Buka hasil CSV", command=self.open_results).pack(side="left")
        ttk.Button(row, text="Buka folder gambar hasil", command=self.open_images).pack(side="left", padx=5)
        nav = ttk.Frame(self.frame)
        nav.pack(fill="x", pady=4)
        self.previous_button = ttk.Button(nav, text="◀ Sebelumnya", command=lambda: self.navigate(-1))
        self.previous_button.pack(side="left")
        self.next_button = ttk.Button(nav, text="Berikutnya ▶", command=lambda: self.navigate(1))
        self.next_button.pack(side="left", padx=4)
        self.pause_button = ttk.Button(nav, text="Jeda tampilan", command=self.toggle_preview)
        self.pause_button.pack(side="left", padx=4)
        ttk.Label(nav, textvariable=self.navigation).pack(side="left", padx=8)
        ttk.Label(self.frame, textvariable=self.totals).pack(anchor="w")
        ttk.Label(self.frame, textvariable=self.status, wraplength=700).pack(anchor="w")
        ttk.Label(self.frame, textvariable=self.details, wraplength=700).pack(anchor="w")
        images = ttk.Frame(self.frame)
        images.pack(fill="both", expand=True)
        self.original = self.image_column(images, "Gambar asli")
        self.annotated = self.image_column(images, "Hasil YOLO")
        self.csv_path = None
        self.images_path = None
        self.update_navigation()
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

    def choose_output(self):
        value = filedialog.askdirectory()
        if value:
            self.output.set(value)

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
            model_name = self.model.get()
            if model_name not in self.models:
                raise ValueError("Pilih model YOLO yang tersedia.")
            output = Path(self.output.get().strip()).expanduser().resolve()
            if not self.output.get().strip():
                raise ValueError("Pilih folder penyimpanan hasil.")
            if self.save_images.get() and source.is_dir() and output.is_relative_to(source.resolve()):
                raise ValueError("Folder hasil gambar harus berada di luar folder sumber.")
            output.mkdir(parents=True, exist_ok=True)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Snapshot", str(exc))
            return
        while not self.updates.empty():
            self.updates.get_nowait()
        self.history.clear()
        self.index = -1
        self.auto_preview = True
        self.pause_button.configure(text="Jeda tampilan")
        self.update_navigation()
        self.totals.set("Total deteksi gambar: Mobil 0 | Motor 0")
        for label in (self.original, self.annotated):
            label.configure(image="", text="")
            label.image = None
        self.stop.clear()
        self.start_button.configure(state="disabled")
        self.save_checkbox.configure(state="disabled")
        self.model_selector.configure(state="disabled")
        self.output_entry.configure(state="disabled")
        self.output_button.configure(state="disabled")
        self.status.set(f"Memuat {model_name}...")
        self.details.set("")
        stamp = datetime.now(ZoneInfo("Asia/Jakarta")).strftime("%Y%m%d_%H%M%S_%f")
        self.csv_path = output / f"snapshot_{Path(model_name).stem}_{stamp}.csv"
        self.images_path = self.csv_path.parent / (self.csv_path.stem + "_images") if self.save_images.get() else None
        self.worker = threading.Thread(target=self.run, args=(source, self.device.get(), confidence, size, self.follow.get() and source.is_dir(), self.csv_path, self.images_path, model_name), daemon=True)
        self.worker.start()

    def emit(self, update):
        self.updates.put(update)

    def run(self, source, device, confidence, size, follow, csv_path, images_path=None, model_name="yolo11n.pt"):
        try:
            import torch
            from ultralytics import YOLO
            device = ("0" if torch.cuda.is_available() else "cpu") if device == "auto" else device
            model = YOLO(model_name)
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            if images_path is not None:
                images_path.mkdir(parents=True, exist_ok=False)
            seen = set()
            processed = 0
            total_car = total_motor = 0
            with csv_path.open("x", newline="", encoding="utf-8-sig") as stream:
                writer = csv.writer(stream)
                writer.writerow(["waktu_proses_wib", "file", "jumlah_mobil", "jumlah_motor", "deteksi_json", "total_deteksi_mobil", "total_deteksi_motor", "file_hasil", "model", "device", "confidence", "input_size", "waktu_inferensi_ms", "nama_snapshot", "path_relatif_snapshot", "sha256_snapshot", "ukuran_snapshot_byte"])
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
                            frame, key, digest = read_snapshot(path)
                            if key in seen:
                                continue
                        except (OSError, ValueError):
                            continue
                        started = time.perf_counter()
                        result = model.predict(frame, classes=list(CLASSES), conf=confidence, imgsz=size, device=device, verbose=False)[0]
                        elapsed_ms = (time.perf_counter() - started) * 1000
                        detections = []
                        counts = {"mobil": 0, "motor": 0}
                        for cls, conf, xy in zip(result.boxes.cls.tolist(), result.boxes.conf.tolist(), result.boxes.xyxy.tolist()):
                            name = CLASSES[int(cls)]
                            counts[name] += 1
                            detections.append({"kelas": name, "confidence": round(conf, 4), "xyxy": [round(x, 2) for x in xy]})
                        saved = ""
                        if images_path is not None:
                            target = images_path / f"{processed + 1:06d}_{path.stem[:100]}_{Path(model_name).stem}.jpg"
                            temporary = target.with_suffix(".tmp")
                            annotate_snapshot(frame, detections).save(temporary, format="JPEG", quality=95)
                            temporary.replace(target)
                            saved = str(target)
                        total_car += counts["mobil"]
                        total_motor += counts["motor"]
                        writer.writerow([datetime.now(ZoneInfo("Asia/Jakarta")).isoformat(), str(path), counts["mobil"], counts["motor"], json.dumps(detections), total_car, total_motor, saved, model_name, device, confidence, size, round(elapsed_ms, 2), path.name, path.relative_to(source).as_posix() if source.is_dir() else path.name, digest, key[1]])
                        stream.flush()
                        seen.add(key)
                        processed += 1
                        self.emit(("image", path, key, detections, counts, total_car, total_motor, f"{model_name} | {device}"))
                    if not follow:
                        break
                    if processed == 0:
                        self.emit(("status", "Menunggu gambar JPEG/PNG yang dapat dibaca..."))
                    self.stop.wait(1)
            self.emit(("done", f"Selesai: {processed} gambar. CSV: {csv_path}"))
        except Exception as exc:
            self.emit(("done", f"Error snapshot: {exc}"))

    def update_navigation(self):
        self.navigation.set(f"{self.index + 1} / {len(self.history)}")
        self.previous_button.configure(state="normal" if self.index > 0 else "disabled")
        self.next_button.configure(state="normal" if self.index < len(self.history) - 1 else "disabled")

    def navigate(self, offset):
        index = self.index + offset
        if 0 <= index < len(self.history):
            self.auto_preview = False
            self.pause_button.configure(text="Lanjut tampilan")
            self.index = index
            self.show_current()

    def toggle_preview(self):
        self.auto_preview = not self.auto_preview
        self.pause_button.configure(text="Jeda tampilan" if self.auto_preview else "Lanjut tampilan")
        if self.auto_preview and self.history:
            self.index = len(self.history) - 1
            self.show_current()

    def show_current(self):
        if not 0 <= self.index < len(self.history):
            return
        path, key, detections, counts = self.history[self.index]
        self.details.set(f"{path.name} | Gambar ini: Mobil {counts['mobil']} | Motor {counts['motor']}")
        self.update_navigation()
        try:
            original, current_key, _ = read_snapshot(path)
            if key != current_key:
                raise ValueError("File telah berubah.")
            annotated = annotate_snapshot(original, detections)
            for label, image in ((self.original, original), (self.annotated, annotated)):
                image.thumbnail((max(100, self.frame.winfo_width() // 2 - 20), max(100, self.frame.winfo_height() - 240)))
                photo = ImageTk.PhotoImage(image, master=label)
                label.configure(image=photo, text="")
                label.image = photo
        except (OSError, ValueError) as exc:
            for label in (self.original, self.annotated):
                label.configure(image="", text="Gambar tidak tersedia")
                label.image = None
            self.details.set(f"{path.name} | {exc}")

    def poll(self):
        changed = False
        while True:
            try:
                update = self.updates.get_nowait()
            except queue.Empty:
                break
            if update[0] == "image":
                _, path, key, detections, counts, total_car, total_motor, device = update
                self.history.append((path, key, detections, counts))
                self.totals.set(f"Total deteksi gambar: Mobil {total_car} | Motor {total_motor}")
                self.status.set(f"{device} | {len(self.history)} gambar diproses")
                changed = True
            else:
                self.status.set(update[1])
        if changed:
            if self.auto_preview or self.index < 0:
                self.index = len(self.history) - 1
                self.show_current()
            else:
                self.update_navigation()
        if self.worker and not self.worker.is_alive():
            self.start_button.configure(state="normal")
            self.save_checkbox.configure(state="normal")
            self.model_selector.configure(state="readonly")
            self.output_entry.configure(state="normal")
            self.output_button.configure(state="normal")
        self.frame.after(100, self.poll)

    def halt(self):
        self.stop.set()

    def open_results(self):
        if self.csv_path and self.csv_path.is_file():
            import os
            os.startfile(str(self.csv_path))
        else:
            messagebox.showinfo("Snapshot", "Belum ada hasil CSV.")

    def open_images(self):
        if self.images_path and self.images_path.is_dir():
            import os
            os.startfile(str(self.images_path))
        else:
            messagebox.showinfo("Snapshot", "Aktifkan Simpan gambar hasil deteksi sebelum Mulai YOLO.")
