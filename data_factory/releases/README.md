# Generated releases

Run `python -m data_factory.build_all --release-id <id>` from the repository root.

Release contents are intentionally version-controlled. This ensures every teammate receives the same generated and human-reviewed records, and lets a Git commit or tag freeze the exact evaluation set.

Commit these items:

- M1 conversations, annotations, and review status;
- M2 generated images, phone recaptures, labels, and review status;
- M3 inspection report and data manifest;
- M4 document manifest, question set, citations, and review status;
- M5 scenarios and review status;
- release and validation manifests.

Do not commit `m3/case_files/`; those extracted CSV files are large and reproducible from the official archive. The original LBNL ZIP and source manuals belong in `data_factory/work/`, which is also ignored. Before committing phone photos, crop the frame and remove metadata or background details that should not enter the repository.
