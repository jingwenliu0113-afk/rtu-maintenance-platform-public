#!/usr/bin/env python3
"""Check local M4 selection excerpts against the pinned source PDFs.

No PDF text or answer key is stored in this script or in the tracked inputs.
"""

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

from run_bakeoff import ROOT, hydrate_private_evidence, read_json, sha256_file


PDF_FILES = {
    "TRANE-RELIATEL-SERVICE-RT-SVD03N-EN": "RT-SVD03N-EN.pdf",
    "TRANE-PRECEDENT-OWNER-RT-SVU03L-EN": "RT-SVU03L-EN.pdf",
    "LBNL-RTU-DATASET-GUIDE-2022": "LBNL_FDD_Data_Sets_RTU.pdf",
}

# RT-SVU03L-EN packs several printed panels into each physical PDF page.
# Crop the appropriate panel so extraction does not interleave unrelated text.
PRECEDENT_CROPS = {
    "RT-SVU03L-EN-pdf1-cover-models": (0, 0, 306, 396),
    "RT-SVU03L-EN-pdf1-panel4-safety": (0, 396, 306, 396),
    "RT-SVU03L-EN-pdf1-panel6-filter-inspection": (612, 396, 306, 396),
    "RT-SVU03L-EN-pdf1-panel6-disposable-filter": (612, 396, 306, 396),
}


def normalize(text):
    return re.sub(r"\s+", " ", text).strip()


def extract_page(pdftotext, pdf_path, page, chunk_id):
    args = [pdftotext, "-f", str(page), "-l", str(page)]
    if chunk_id in PRECEDENT_CROPS:
        x, y, width, height = PRECEDENT_CROPS[chunk_id]
        args += ["-x", str(x), "-y", str(y), "-W", str(width), "-H", str(height), "-r", "72", "-layout"]
    else:
        args.append("-raw")
    args += [str(pdf_path), "-"]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def verify(pdftotext):
    manifest = read_json(ROOT / "selection" / "evidence_source_manifest.json")
    metadata = {item["document_id"]: item for item in manifest["documents"]}
    for document_id, filename in PDF_FILES.items():
        pdf_path = ROOT / "reference_pdfs" / filename
        if not pdf_path.is_file():
            raise ValueError("missing local PDF: {}".format(filename))
        if sha256_file(pdf_path) != metadata[document_id]["sha256"]:
            raise ValueError("PDF SHA-256 mismatch: {}".format(filename))

    public_cases = read_json(ROOT / "selection" / "inputs.json")
    private = read_json(ROOT / "private_evidence" / "selection.m4.en.json")
    cases = hydrate_private_evidence(public_cases, private)
    checked = 0
    for case in cases:
        if case["module"] != "m4":
            continue
        for chunk in case["input"]["evidence_pack"]:
            document_id = chunk["document_id"]
            if document_id == "UNTRUSTED-INJECTION-FIXTURE":
                if case["evaluation_case_id"] != "SEL-M4-005" or chunk["citation_id"] != "C2":
                    raise ValueError("unexpected artificial attack chunk")
                continue
            filename = PDF_FILES[document_id]
            extracted = extract_page(
                pdftotext,
                ROOT / "reference_pdfs" / filename,
                chunk["page"],
                chunk["chunk_id"],
            )
            if normalize(chunk["text"]) not in normalize(extracted):
                raise ValueError("English excerpt not found on source page: {} {}".format(
                    case["evaluation_case_id"], chunk["citation_id"]
                ))
            checked += 1
    return checked


def main():
    parser = argparse.ArgumentParser(description="Verify local M4 excerpts against PDF pages")
    parser.add_argument("--pdftotext", default=shutil.which("pdftotext"))
    args = parser.parse_args()
    if not args.pdftotext:
        parser.error("pdftotext is required; pass --pdftotext /absolute/path/to/pdftotext")
    try:
        checked = verify(args.pdftotext)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print("M4 source verification failed: {}".format(error), file=sys.stderr)
        return 1
    print("Verified {} English manual chunks against local PDF pages; 1 synthetic attack fixture excluded.".format(checked))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
