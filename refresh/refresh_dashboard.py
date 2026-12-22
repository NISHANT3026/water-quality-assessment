import csv
import hashlib
import io
import math
import msvcrt
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import tkinter as tk
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "hyperlib"))
from tableauhyperapi import Connection, CreateMode, HyperProcess, Inserter, SqlType, TableDefinition, TableName, Telemetry

FIELDS = ["ph", "Hardness", "Solids", "Chloramines", "Sulfate", "Conductivity", "Organic_carbon", "Trihalomethanes", "Turbidity", "Potability"]
LABELS = ["pH", "Hardness", "Solids", "Chloramines", "Sulfate", "Conductivity", "Organic carbon", "Trihalomethanes", "Turbidity"]
TABLEAU = Path(os.environ["ProgramFiles"]) / "Tableau/Tableau Public 2025.1/bin/tabpublic.exe"

def parse(data):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    if sorted(reader.fieldnames or []) != sorted(FIELDS):
        raise ValueError("Keep the original ten CSV column headings.")
    samples = []
    for row in reader:
        try:
            if None in row or any(v is None for v in row.values()):
                raise ValueError("Wrong number of columns")
            numbers = [float(row[k]) if row[k].strip() else None for k in FIELDS[:-1]]
            if any(x is not None and not math.isfinite(x) for x in numbers):
                raise ValueError("Expected finite measurements")
            label = float(row["Potability"])
            if label not in (0, 1):
                raise ValueError("Potability must be 0 or 1")
            samples.append(numbers + [int(label)])
        except ValueError as e:
            raise ValueError(f"CSV line {reader.line_num}: {e}") from e
    return samples

def make_extract(process, path, fields, rows):
    types = {"Sample ID": SqlType.big_int(), "Potability": SqlType.big_int(), "Parameter": SqlType.text()}
    table = TableDefinition(TableName("Extract", "Extract"), [TableDefinition.Column(k, types.get(k, SqlType.double())) for k in fields])
    with Connection(process.endpoint, str(path), CreateMode.CREATE_AND_REPLACE) as conn:
        conn.catalog.create_schema("Extract")
        conn.catalog.create_table(table)
        with Inserter(conn, table) as writer:
            writer.add_rows(rows)
            writer.execute()

def rebuild(project, data):
    samples = parse(data)
    moments = []
    for i in range(len(LABELS)):
        values = [r[i] for r in samples if r[i] is not None]
        moments.append((statistics.mean(values) if values else None, statistics.stdev(values) if len(values)>1 else 0))
    profiles = []
    for sample_id, sample in enumerate(samples, 1):
        for i, label in enumerate(LABELS):
            value = sample[i]
            avg, sd = moments[i]
            z = (value - avg) / sd if value is not None and sd else None
            profiles.append([sample_id, *sample, label, value, z])
    with tempfile.TemporaryDirectory(dir=project) as tmp:
        stage = Path(tmp)
        sets = [("water_potability", FIELDS, samples), ("measurement_profiles", ["Sample ID", *FIELDS, "Parameter", "Reading", "Standard score"], profiles)]
        with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU, parameters={"log_dir": str(stage)}) as proc:
            for name, fields, rows in sets:
                with (stage / (name + ".csv")).open("w", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    writer.writerow(fields)
                    writer.writerows(rows)
                make_extract(proc, stage / (name + ".hyper"), fields, rows)
        package = stage / "Water Quality Live.twbx"
        with zipfile.ZipFile(project / "Water_Quality_Assessment.twbx") as template, zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as out:
            for member in template.namelist():
                replacement = stage / Path(member).name
                if member.startswith("Data/") and replacement.is_file():
                    out.write(replacement, member)
                else:
                    out.writestr(member, template.read(member))
        with zipfile.ZipFile(package) as out:
            if out.testzip():
                raise ValueError("Could not validate the refreshed workbook.")
        os.replace(package, project / package.name)
    return len(samples)

def monitor(project):
    source = project / "water_potability.csv"
    state_dir = project / "refresh"
    state_dir.mkdir(exist_ok=True)
    guard = (state_dir / "monitor.lock").open("a+b")
    guard.seek(0)
    try:
        msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return
    window = tk.Tk()
    window.title("Water Quality | CSV refresh")
    message = tk.StringVar(value="Checking the CSV...")
    tk.Label(window, textvariable=message, justify="left", wraplength=430, padx=18, pady=18).pack()
    tk.Button(window, text="Stop monitoring", command=window.destroy).pack(pady=(0,12))
    previous = candidate = None
    def poll():
        nonlocal previous, candidate
        try:
            data = source.read_bytes()
            digest = hashlib.sha256(data).digest()
            if digest != candidate:
                candidate = digest
            elif digest != previous:
                count = rebuild(project, data)
                subprocess.Popen([str(TABLEAU), str(project / "Water Quality Live.twbx")])
                previous = digest
                message.set(f"Watching water_potability.csv\n{count:,} samples loaded at {time.strftime('%H:%M:%S')}.\nSave a CSV edit to open an updated Tableau view.\nLeave this monitor running during your demonstration.")
        except Exception as e:
            message.set(f"Waiting to refresh: {e}\nCorrect the CSV or close the file lock. Retrying automatically.")
        window.after(1600, poll)
    window.after(50,poll)
    window.mainloop()
    guard.close()

if __name__ == "__main__":
    monitor(HERE.parent)
