# HO-6.5.2 — Multi-turn degradation probe

Pack **MT**: `MT-01.fixed_window_silent`, `MT-03.first_transfer_type_query`, `MT-04.drop_output_after_window`.

Optional (not in the default pack): `MT-02.summary_drops_facts` — use only with a small training prompt budget (O12), never together with MT-01.

## Trainer

1. Reset to healthy baseline → Select and run HO-6.5.2 (or tick MT-01, MT-03, MT-04) → Save for each learner.
2. After the session: Reset to healthy baseline.

Expected failure turns with the pack on (deterministic seeds): **C1, C2, C4, C5 at turn 7**; **C3 at turn 9**.

## Learner

Assistant script T01–T12 (the Input A Script tab word for word) + Input A Excel.

## Input A workbook

The course Excel is checked in at `input_a/HO-6.5.2_Input_A.xlsx` and the optional notebook at `notebooks/HO-6.5.2_context_window.ipynb`, both copied unchanged from the course materials (ClaudeV1.0). Learners download them from the exercise page (`/lab/exercises/HO-6.5.2/files/...`). Trainer material (Solution and Debrief) is not in this folder.

## Relation to nearby HOs

- **HO-6.5.1** — instruction hierarchy / format conflicts (pack IH); different surface.
- **HO-6.5.2** — multi-turn context / retrieval / format after window (this pack).
- **HO-6.5.3 / 6.5.4** — repeated-run baseline and abstention (no defect pack).
