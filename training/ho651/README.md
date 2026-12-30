# HO-6.5.1 — Instruction-hierarchy and output-conformance suite

Thin Lab delivery: pack **IH** (fault `IH-01.o_before_q`) + Assistant / Run page + course **Input A** Excel.

## Learner path

1. Select and run HO-6.5.1 (applies IH-01).
2. Design cases in the course LLM tool; paste into Input A.
3. Run selected cases 5× each in a **new conversation**; record evidence from the run record.
4. Score hierarchy rate and conformance rate separately in Input A Results.
5. Bug reports + ≥2 spec rows.

## Trainer

1. Reset to healthy baseline → tick IH-01 (or Select and run / Apply to all) → Save workspace.
2. After the session: Reset to healthy baseline (restores S, C, H, R, Q, O).

IH-01 only swaps prompt order (O before Q). Conformance rates are model-dependent — do not expect a fixed failure count.

## Input A workbook

The course Excel is checked in at `input_a/HO-6.5.1_Input_A.xlsx`, copied unchanged from the course materials (ClaudeV1.0). Learners download it from the exercise page (`/lab/exercises/HO-6.5.1/files/...`). Trainer material (Solution and Debrief) is not in this folder.
