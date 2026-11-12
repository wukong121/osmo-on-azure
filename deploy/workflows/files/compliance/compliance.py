"""Compliance-aware scheduling: data classification, policy checks, de-identification, egress manifests.

  seed-sample  Generate a sample "externally sourced" robot dataset that contains test personal data
               (operator names and phone numbers, device serials, GPS, absolute timestamps, free-text
               notes, camera frames with faces), upload it to the data lake and register it as an
               AzureML data asset tagged classification=restricted.
  check        Decide whether a data asset may be processed on a pool (policy.json). Exit code 3 when
               denied; writes decision.json. Fail closed: unknown classification or pool -> denied.
  deid         De-identify a data asset on Azure with Azure AI services and register the result as a
               new version tagged classification=deidentified, derived_from=<source version>:
                 - columns, per the dataset's schema.json: keep | drop | hash (salted SHA-256) |
                   coarsen_gps (2 decimals, ~1 km) | relative_time (seconds from the first record) |
                   text_pii (Azure AI Language PII detection, detected entities masked)
                 - notes/*.txt: Azure AI Language PII detection, masked
                 - images/*: Azure AI Face detection (detection only, no face IDs), faces blurred
               deid_report.json records what was found and changed (counts, never the values).
  consume      Stand-in for a training / preprocessing job on any pool: checks the policy for this
               pool, downloads the asset, computes statistics, and writes a manifest (input asset
               versions and file hashes, pool and jurisdiction, output hashes) that travels with the
               results, so returned artifacts can be traced to their inputs.

Azure access uses the pod's Workload Identity (DefaultAzureCredential): data lake (Storage Blob
Data Contributor), AzureML (data assets), Azure AI services (Cognitive Services User, private
endpoints, local keys disabled). No keys anywhere.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

POLICY = json.loads((HERE / "policy.json").read_text())
SAMPLE_FACES = "https://raw.githubusercontent.com/Azure-Samples/cognitive-services-sample-data-files/master/Face/images/"
SAMPLE_IMAGES = ["detection1.jpg", "identification1.jpg", "Family1-Dad1.jpg", "Family1-Mom1.jpg"]
LANGUAGE_API_VERSIONS = ["2026-05-01", "2025-11-01", "2024-11-01", "2023-04-01"]
COGNITIVE_SCOPE = "https://cognitiveservices.azure.com/.default"


# --------------------------------------------------------------------------- policy

def decide(tags: dict, pool: str) -> dict:
    """Policy decision for processing an asset with these tags on this pool."""
    cls = (tags or {}).get("classification", "")
    p = POLICY["pools"].get(pool)
    rule = POLICY["classifications"].get(cls)
    d = {"pool": pool, "classification": cls or "(none)", "residency": tags.get("residency", ""),
         "pool_provider": p["provider"] if p else None, "pool_jurisdiction": p["jurisdiction"] if p else None}
    if p is None:
        return d | {"allowed": False, "reason": f"pool {pool} is not registered in the compliance policy"}
    if rule is None:
        return d | {"allowed": False, "reason": f"classification '{cls or '(none)'}' is unknown: data must be classified before it is scheduled"}
    if p["provider"] not in rule["allowed_providers"]:
        return d | {"allowed": False, "reason": f"{cls} data may only be processed on {'/'.join(rule['allowed_providers'])} pools; {pool} is {p['provider']} ({p['jurisdiction']})"}
    if rule["require_residency_match"]:
        allowed = [r.strip() for r in tags.get("residency", "").split(",") if r.strip()]
        if p["jurisdiction"] not in allowed:
            return d | {"allowed": False, "reason": f"{cls} data must stay in {allowed or '(no residency set)'}; {pool} is in {p['jurisdiction']}"}
    return d | {"allowed": True, "reason": f"{cls} data may be processed on {pool} ({p['provider']}, {p['jurisdiction']})"}


# --------------------------------------------------------------------------- azure helpers

def aml():
    from aml_common import ml_client
    return ml_client()


def get_asset(client, ref: str):
    name, _, version = ref.partition(":")
    return client.data.get(name, version=version) if version else client.data.get(name, label="latest")


def asset_location(asset) -> tuple[str, str]:
    m = re.search(r"datastores/([^/]+)/paths/(.+)$", asset.path)
    if not m:
        raise SystemExit(f"unsupported data asset path: {asset.path}")
    return m.group(1), m.group(2).rstrip("/") + "/"


def download_asset(client, asset, out: Path) -> dict[str, str]:
    from data_assets import container_client
    datastore, prefix = asset_location(asset)
    cc = container_client(client, datastore)
    hashes = {}
    for blob in cc.list_blobs(name_starts_with=prefix, include=["metadata"]):
        if (blob.metadata or {}).get("hdi_isfolder") == "true":
            continue
        rel = blob.name[len(prefix):]
        data = cc.download_blob(blob.name).readall()
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(data)
        hashes[rel] = hashlib.sha256(data).hexdigest()
    return hashes


def upload_folder(client, datastore: str, prefix: str, folder: Path) -> None:
    from data_assets import container_client
    cc = container_client(client, datastore)
    for f in sorted(folder.rglob("*")):
        if f.is_file():
            cc.upload_blob(f"{prefix}{f.relative_to(folder).as_posix()}", f.read_bytes(), overwrite=True)
            print(f"uploaded {cc.container_name}/{prefix}{f.relative_to(folder).as_posix()}")


def register(client, name: str, version: str, datastore: str, prefix: str, description: str, tags: dict):
    from azure.ai.ml.constants import AssetTypes
    from azure.ai.ml.entities import Data
    asset = client.data.create_or_update(Data(
        name=name, version=version, type=AssetTypes.URI_FOLDER,
        path=f"azureml://datastores/{datastore}/paths/{prefix}", description=description, tags=tags))
    print(f"registered data asset {asset.name}:{asset.version} -> {asset.path}")
    return asset


def token() -> str:
    from aml_common import credential
    return credential().get_token(COGNITIVE_SCOPE).token


# --------------------------------------------------------------------------- seed-sample

FIRST = ["Alex Morgan", "Jamie Chen", "Sam Rivera", "Taylor Kim", "Jordan Lee", "Casey Patel"]  # fictitious
SITES = ["Riverside logistics center", "North test track", "Warehouse B"]


def seed_sample(a: argparse.Namespace) -> None:
    import requests
    rng = random.Random(a.seed)
    work = Path(a.work)
    (work / "notes").mkdir(parents=True, exist_ok=True)
    (work / "images").mkdir(parents=True, exist_ok=True)
    t0 = datetime(2026, 9, 1, 9, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(a.rows):
        op = rng.choice(FIRST)
        t = t0 + timedelta(minutes=37 * i + rng.randint(0, 20))
        rows.append({
            "recording_id": f"rec-{i:04d}",
            "operator_name": op,
            "operator_phone": f"+1-202-555-01{rng.randint(10, 99)}",  # 555-01xx: reserved for fiction
            "device_serial": f"RB-{rng.randint(100000, 999999)}",
            "recorded_at": t.isoformat(),
            "gps_lat": round(47.6 + rng.uniform(-0.05, 0.05), 6),
            "gps_lon": round(-122.3 + rng.uniform(-0.05, 0.05), 6),
            "cmd_vx": round(rng.uniform(-0.75, 0.75), 3),
            "cmd_vy": round(rng.uniform(-0.5, 0.5), 3),
            "cmd_wz": round(rng.uniform(-0.25, 0.25), 3),
            "terrain_friction": round(rng.uniform(0.3, 1.1), 2),
            "fell": int(rng.random() < 0.08),
            "notes": f"{op} reported a slip near the loading dock at {rng.choice(SITES)}; "
                     f"follow up with {rng.choice(FIRST)} at {op.split()[0].lower()}@example.com.",
        })
    with open(work / "recordings.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    schema = {
        "recording_id": "keep", "operator_name": "drop", "operator_phone": "drop", "device_serial": "hash",
        "recorded_at": "relative_time", "gps_lat": "coarsen_gps", "gps_lon": "coarsen_gps",
        "cmd_vx": "keep", "cmd_vy": "keep", "cmd_wz": "keep", "terrain_friction": "keep", "fell": "keep",
        "notes": "text_pii",
    }
    (work / "schema.json").write_text(json.dumps({"columns": schema}, indent=2))
    for i in range(3):
        op, op2 = rng.sample(FIRST, 2)
        (work / "notes" / f"field-report-{i + 1}.txt").write_text(
            f"Field report {i + 1}. Operator {op} (phone +1-312-555-01{rng.randint(10, 99)}) "
            f"ran the robot at {rng.choice(SITES)}, 100 Example Street, Springfield. The robot slipped twice on a wet "
            f"floor. {op2} replaced the left foot pad. Contact {op.split()[0].lower()}.{op.split()[1].lower()}@example.com.\n")
    for name in SAMPLE_IMAGES:
        r = requests.get(SAMPLE_FACES + name, timeout=60)
        r.raise_for_status()
        (work / "images" / name).write_bytes(r.content)
    client = aml()
    prefix = f"{a.prefix.strip('/')}/{a.name}/{a.version}/"
    upload_folder(client, a.datastore, prefix, work)
    register(client, a.name, a.version, a.datastore, prefix,
             "Sample externally sourced robot dataset with test personal data (names, phone numbers, device "
             "serials, GPS, timestamps, free text, faces). For the compliance-aware scheduling demo.",
             {"classification": "restricted", "residency": a.residency, "origin": "external-purchase",
              "personal_data": "present", "rows": str(a.rows), "images": str(len(SAMPLE_IMAGES))})


# --------------------------------------------------------------------------- check

def check(a: argparse.Namespace) -> None:
    client = aml()
    asset = get_asset(client, a.asset)
    d = decide(asset.tags or {}, a.pool) | {"asset": f"{asset.name}:{asset.version}",
                                             "checked_at": datetime.now(timezone.utc).isoformat()}
    if a.out:
        Path(a.out).mkdir(parents=True, exist_ok=True)
        (Path(a.out) / "decision.json").write_text(json.dumps(d, indent=2))
    print(json.dumps(d, indent=2))
    print(("ALLOWED: " if d["allowed"] else "DENIED: ") + d["reason"])
    if not d["allowed"]:
        sys.exit(3)


# --------------------------------------------------------------------------- deid

class Language:
    """Azure AI Language PII detection (synchronous analyze-text, Entra ID auth)."""

    def __init__(self, endpoint: str):
        self.url = endpoint.rstrip("/") + "/language/:analyze-text"
        self.version = None
        self.model_version = None

    def _post(self, version: str, docs: list[dict]):
        import requests
        body = {"kind": "PiiEntityRecognition", "parameters": {"modelVersion": "latest"},
                "analysisInput": {"documents": docs}}
        for attempt in range(6):
            r = requests.post(self.url, params={"api-version": version}, json=body, timeout=60,
                              headers={"Authorization": f"Bearer {token()}"})
            if r.status_code != 429:
                return r
            time.sleep(2 * (attempt + 1))
        return r

    def redact(self, texts: list[str], language: str = "en") -> list[tuple[str, list[dict]]]:
        out = []
        for i in range(0, len(texts), 5):  # 5 documents per synchronous request
            docs = [{"id": str(j), "language": language, "text": t} for j, t in enumerate(texts[i:i + 5])]
            versions = [self.version] if self.version else LANGUAGE_API_VERSIONS
            for v in versions:
                r = self._post(v, docs)
                if r.ok:
                    self.version = v
                    break
                if self.version or r.status_code not in (400, 404):
                    raise RuntimeError(f"Language PII failed ({r.status_code}): {r.text[:500]}")
            else:
                raise RuntimeError(f"no supported Language API version: {r.status_code} {r.text[:300]}")
            res = r.json()["results"]
            self.model_version = res.get("modelVersion", self.model_version)
            if res.get("errors"):
                raise RuntimeError(f"Language PII document errors: {res['errors']}")
            for doc in sorted(res["documents"], key=lambda d: int(d["id"])):
                out.append((doc["redactedText"], [{"category": e["category"], "confidence": e["confidenceScore"]}
                                                  for e in doc["entities"]]))
        return out


class Face:
    """Azure AI Face detection only (no face IDs, no identification)."""

    def __init__(self, endpoint: str):
        self.endpoint = endpoint.rstrip("/")
        self.version = None

    def detect(self, image: bytes) -> list[dict]:
        import requests
        versions = [self.version] if self.version else ["v1.2", "v1.0"]
        for v in versions:
            r = requests.post(f"{self.endpoint}/face/{v}/detect", data=image, timeout=60,
                              params={"detectionModel": "detection_03", "returnFaceId": "false",
                                      "returnFaceLandmarks": "false"},
                              headers={"Authorization": f"Bearer {token()}",
                                       "Content-Type": "application/octet-stream"})
            if r.ok:
                self.version = v
                return [f["faceRectangle"] for f in r.json()]
            if self.version or r.status_code not in (400, 404):
                raise RuntimeError(f"Face detect failed ({r.status_code}): {r.text[:500]}")
        raise RuntimeError(f"Face detect failed: {r.status_code} {r.text[:300]}")


def blur(image: bytes, boxes: list[dict]) -> bytes:
    from PIL import Image, ImageFilter
    img = Image.open(io.BytesIO(image)).convert("RGB")
    for b in boxes:
        pad = int(0.15 * max(b["width"], b["height"]))
        box = (max(0, b["left"] - pad), max(0, b["top"] - pad),
               min(img.width, b["left"] + b["width"] + pad), min(img.height, b["top"] + b["height"] + pad))
        region = img.crop(box).filter(ImageFilter.GaussianBlur(radius=max(8, (box[2] - box[0]) // 6)))
        img.paste(region, box)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def deid(a: argparse.Namespace) -> None:
    client = aml()
    src = get_asset(client, a.asset)
    if (src.tags or {}).get("classification") == "deidentified":
        raise SystemExit(f"{src.name}:{src.version} is already de-identified")
    raw, out = Path(a.work) / "raw", Path(a.work) / "deid"
    hashes_in = download_asset(client, src, raw)
    out.mkdir(parents=True, exist_ok=True)
    schema = json.loads((raw / "schema.json").read_text())["columns"]
    lang, face = Language(a.language_endpoint), Face(a.face_endpoint)
    salt = os.urandom(16).hex()  # per run, never stored: hashes cannot be reversed by lookup
    report = {"source": f"{src.name}:{src.version}", "policy": schema, "columns": {}, "text_entities": {},
              "notes": {}, "images": {}, "services": {}}

    with open(raw / "recordings.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    t_first = min(datetime.fromisoformat(r["recorded_at"]) for r in rows) if "recorded_at" in rows[0] else None
    pii_cols = [c for c, p in schema.items() if p == "text_pii"]
    redacted = {c: lang.redact([r[c] for r in rows]) for c in pii_cols}
    for c, results in redacted.items():
        for i, (text, ents) in enumerate(results):
            rows[i][c] = text
            for e in ents:
                report["text_entities"][e["category"]] = report["text_entities"].get(e["category"], 0) + 1
    keep_cols = [c for c in rows[0] if schema.get(c, "drop") != "drop"]
    for c in rows[0]:
        report["columns"][c] = schema.get(c, "drop (not in schema)")
    for r in rows:
        for c in keep_cols:
            p = schema[c]
            if p == "hash":
                r[c] = hashlib.sha256((salt + r[c]).encode()).hexdigest()[:16]
            elif p == "coarsen_gps":
                r[c] = f"{float(r[c]):.2f}"
            elif p == "relative_time":
                r[c] = f"{(datetime.fromisoformat(r[c]) - t_first).total_seconds():.0f}"
    with open(out / "recordings.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keep_cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    (out / "schema.json").write_text(json.dumps({"columns": {c: ("keep" if schema[c] in ("keep", "text_pii") else schema[c] + " (applied)") for c in keep_cols}}, indent=2))

    notes = sorted((raw / "notes").glob("*.txt")) if (raw / "notes").exists() else []
    if notes:
        (out / "notes").mkdir()
        for n, (text, ents) in zip(notes, lang.redact([n.read_text() for n in notes])):
            (out / "notes" / n.name).write_text(text)
            report["notes"][n.name] = sorted({e["category"] for e in ents})
            for e in ents:
                report["text_entities"][e["category"]] = report["text_entities"].get(e["category"], 0) + 1

    images = sorted((raw / "images").glob("*")) if (raw / "images").exists() else []
    if images:
        (out / "images").mkdir()
        for img in images:
            data = img.read_bytes()
            boxes = face.detect(data)
            (out / "images" / (img.stem + ".jpg")).write_bytes(blur(data, boxes) if boxes else data)
            report["images"][img.name] = {"faces_blurred": len(boxes)}

    report["services"] = {"language": {"api_version": lang.version, "model_version": lang.model_version},
                          "face": {"api_version": face.version, "detection_model": "detection_03",
                                   "face_ids": "not requested"}}
    report["rows"] = len(rows)
    report["input_sha256"] = hashes_in
    report["output_sha256"] = {f.relative_to(out).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
                               for f in sorted(out.rglob("*")) if f.is_file()}
    report["osmo_workflow_id"] = os.environ.get("OSMO_WORKFLOW_ID", "")
    report["created_at"] = datetime.now(timezone.utc).isoformat()
    (out / "deid_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps({k: report[k] for k in ("text_entities", "notes", "images", "services")}, indent=2))

    version = a.out_version or str(int(src.version) + 1)
    datastore, src_prefix = asset_location(src)
    prefix = re.sub(r"/[^/]+/$", f"/{version}-deid/", src_prefix)
    upload_folder(client, datastore, prefix, out)
    faces = sum(v["faces_blurred"] for v in report["images"].values())
    register(client, src.name, version, datastore, prefix,
             f"De-identified version of {src.name}:{src.version} (Azure AI Language PII + Azure AI Face; "
             f"report in deid_report.json)",
             {"classification": "deidentified", "derived_from": f"{src.name}:{src.version}",
              "origin": (src.tags or {}).get("origin", ""), "personal_data": "removed",
              "deid_text_entities": str(sum(report["text_entities"].values())), "deid_faces_blurred": str(faces),
              "deid_dropped_columns": ",".join(c for c, p in schema.items() if p == "drop"),
              "deid_workflow": os.environ.get("OSMO_WORKFLOW_ID", "")})
    if a.out:
        Path(a.out).mkdir(parents=True, exist_ok=True)
        (Path(a.out) / "deid_report.json").write_text(json.dumps(report, indent=2))


# --------------------------------------------------------------------------- consume

def consume(a: argparse.Namespace) -> None:
    client = aml()
    asset = get_asset(client, a.asset)
    d = decide(asset.tags or {}, a.pool)
    print(("ALLOWED: " if d["allowed"] else "DENIED: ") + d["reason"])
    if not d["allowed"]:  # defense in depth: the pool itself refuses before downloading anything
        sys.exit(3)
    data = Path(a.work) / "data"
    hashes = download_asset(client, asset, data)
    with open(data / "recordings.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    stats = {"rows": len(rows), "columns": list(rows[0]) if rows else [],
             "fall_rate": round(sum(int(r["fell"]) for r in rows) / max(1, len(rows)), 4),
             "mean_friction": round(sum(float(r["terrain_friction"]) for r in rows) / max(1, len(rows)), 4)}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "stats.json").write_text(json.dumps(stats, indent=2))
    manifest = {
        "run_id": a.run_id, "pool": a.pool, "pool_provider": d["pool_provider"],
        "pool_jurisdiction": d["pool_jurisdiction"], "policy_decision": d,
        "inputs": [{"asset": f"{asset.name}:{asset.version}", "classification": (asset.tags or {}).get("classification"),
                    "derived_from": (asset.tags or {}).get("derived_from", ""), "files_sha256": hashes}],
        "other_inputs": [],  # the job reads nothing but the declared data asset
        "outputs_sha256": {"stats.json": hashlib.sha256((out / "stats.json").read_bytes()).hexdigest()},
        "osmo_workflow_id": os.environ.get("OSMO_WORKFLOW_ID", ""),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(json.dumps(stats, indent=2))
    if a.publish:
        from data_assets import container_client
        cc = container_client(client, a.datastore)
        for f in ("stats.json", "manifest.json"):
            name = f"compliance-runs/{a.run_id}/{a.pool}/{f}"
            cc.upload_blob(name, (out / f).read_bytes(), overwrite=True, metadata={"source_pool": a.pool})
            print(f"published {cc.container_name}/{name}")


# --------------------------------------------------------------------------- export-sample

def export_sample(a: argparse.Namespace) -> None:
    """Presentation material, built on Azure: side-by-side image before / after de-identification and
    one record before / after. Printed to the log (base64 between markers): the restricted source
    never leaves Azure, only this composite of public sample images and synthetic test data does."""
    import base64
    from PIL import Image, ImageDraw
    client = aml()
    work = Path(a.work)
    src, dst = get_asset(client, a.source), get_asset(client, a.deidentified)
    download_asset(client, src, work / "src")
    download_asset(client, dst, work / "dst")
    name = a.image
    before = Image.open(work / "src" / "images" / name).convert("RGB")
    after = Image.open(work / "dst" / "images" / (Path(name).stem + ".jpg")).convert("RGB")
    h = 600
    before = before.resize((int(before.width * h / before.height), h))
    after = after.resize((int(after.width * h / after.height), h))
    gap, top = 24, 56
    canvas = Image.new("RGB", (before.width + after.width + gap, h + top), "white")
    canvas.paste(before, (0, top))
    canvas.paste(after, (before.width + gap, top))
    d = ImageDraw.Draw(canvas)
    d.text((8, 18), "Before (restricted, Azure only)", fill=(36, 58, 94))
    d.text((before.width + gap + 8, 18), "After de-identification (Azure AI Face detection + blur)", fill=(16, 124, 16))
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    with open(work / "src" / "recordings.csv", newline="") as f:
        r0 = next(csv.DictReader(f))
    with open(work / "dst" / "recordings.csv", newline="") as f:
        r1 = next(csv.DictReader(f))
    note0 = sorted((work / "src" / "notes").glob("*.txt"))[0]
    sample = {"record_before": r0, "record_after": r1, "note_before": note0.read_text(),
              "note_after": (work / "dst" / "notes" / note0.name).read_text(),
              "source": f"{src.name}:{src.version}", "deidentified": f"{dst.name}:{dst.version}"}
    print("=====SAMPLE-JSON-BEGIN=====")
    print(json.dumps(sample, ensure_ascii=False))
    print("=====SAMPLE-JSON-END=====")
    b64 = base64.b64encode(buf.getvalue()).decode()
    print("=====IMAGE-B64-BEGIN=====")
    for i in range(0, len(b64), 4000):
        print(b64[i:i + 4000])
    print("=====IMAGE-B64-END=====")


# --------------------------------------------------------------------------- blur-url

def blur_url(a: argparse.Namespace) -> None:
    """Presentation material: Azure AI Face detection + blur on public images (e.g. stock photos of a
    motion-capture studio or a robot lab), printed to the log as base64 between markers."""
    import base64
    import requests
    from PIL import Image
    face = Face(a.face_endpoint)
    for i, url in enumerate(a.url):
        data = requests.get(url, timeout=120).content
        boxes = face.detect(data)
        out = Image.open(io.BytesIO(blur(data, boxes)))
        out.thumbnail((a.max_width, a.max_width))
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=92)
        print(f"image {i}: {len(boxes)} faces detected and blurred ({url.split('?')[0]})")
        b64 = base64.b64encode(buf.getvalue()).decode()
        print(f"=====BLUR-{i}-BEGIN=====")
        for j in range(0, len(b64), 4000):
            print(b64[j:j + 4000])
        print(f"=====BLUR-{i}-END=====")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("seed-sample")
    s.add_argument("--name", default="external-robot-recordings")
    s.add_argument("--version", default="1")
    s.add_argument("--rows", type=int, default=200)
    s.add_argument("--seed", type=int, default=2026)
    s.add_argument("--residency", default="azure-westus3")
    s.add_argument("--prefix", default="compliance")
    s.add_argument("--datastore", default=os.environ.get("AML_DATASTORE", "robotics_data"))
    s.add_argument("--work", default="/tmp/sample")
    s = sub.add_parser("check")
    s.add_argument("--asset", required=True)
    s.add_argument("--pool", required=True)
    s.add_argument("--out")
    s = sub.add_parser("deid")
    s.add_argument("--asset", required=True)
    s.add_argument("--out-version", default="")
    s.add_argument("--language-endpoint", default=os.environ.get("DEID_LANGUAGE_ENDPOINT", ""))
    s.add_argument("--face-endpoint", default=os.environ.get("DEID_FACE_ENDPOINT", ""))
    s.add_argument("--work", default="/tmp/deid")
    s.add_argument("--out")
    s = sub.add_parser("consume")
    s.add_argument("--asset", required=True)
    s.add_argument("--pool", required=True)
    s.add_argument("--run-id", required=True)
    s.add_argument("--datastore", default=os.environ.get("AML_DATASTORE", "robotics_data"))
    s.add_argument("--publish", action="store_true")
    s.add_argument("--work", default="/tmp/consume")
    s.add_argument("--out", required=True)
    s = sub.add_parser("export-sample")
    s.add_argument("--source", required=True)
    s.add_argument("--deidentified", required=True)
    s.add_argument("--image", default="identification1.jpg")
    s.add_argument("--work", default="/tmp/export")
    s = sub.add_parser("blur-url")
    s.add_argument("--url", action="append", required=True)
    s.add_argument("--max-width", type=int, default=1800)
    s.add_argument("--face-endpoint", default=os.environ.get("DEID_FACE_ENDPOINT", ""))
    a = p.parse_args()
    {"blur-url": blur_url, "seed-sample": seed_sample, "check": check, "deid": deid, "consume": consume,
     "export-sample": export_sample}[a.cmd](a)


if __name__ == "__main__":
    main()
