---
name: pptx-mastery
description: Plan, write, teach, illustrate, analyze, design and review presentations for live talks or independent reading. Create, edit, inspect, render and export PowerPoint files
---

# PowerPoint

Use `pptx`, not ZIP or XML edits. Read the indicated files in the supplied skill directory at the relevant step, not the entire library

## Create or redesign

1. Start with the people, not the source. Infer language, prior knowledge, occasion, viewing format and what should change. Ask only about consequential gaps. For newcomers establish what the subject is in everyday language and why it matters before any demo, jargon or instructions. Never assume they know the surrounding field
2. Read `storytelling.md`. Choose a structure for the actual task. Plan privately from audience questions, not source headings. Resolve each promise with a concrete answer. For broad coverage separate the main path from optional depth. Never invent evidence
3. Before layout read `design.md`, `visuals.md` and `layouts.md`. Inspect assets. Sketch each slide as one idea, a dominant visual or phrase and its place in the sequence. Use one base background, never alternate themes by slide. Group sparse text around the subject. No automatic header, subtitle, columns, badges or takeaway bars
4. Before scaling up, build and render three representative slides together (or all if fewer). Include the opening, hardest explanation and payoff. Apply `quality-check.md` to their content and silhouettes. Revise weak frames before building the rest in sections. Reuse styling, not a page generator. Keep text, data and diagrams editable

## Other requests

- For an outline use `storytelling.md`. For critique use `quality-check.md`. Deliver the requested analysis without changing files
- For edits read `editing.md`. Preserve scope and design unless asked to redesign. Use `read` for the outline and slide-local IDs, `inspect` for details. Write a copy with `out` unless asked to modify the original
- For inspection or export alone perform only the requested operation

## Execute and verify

Find syntax in `operations.md` with `grep`. Slide 0 exists on creation. Track shifting indices and returned IDs. Use `overwrite:false` for new destinations

Check saved content, `validate` and render every new or changed slide to PNG. With vision open previews via `read`. Review the whole sequence as well as individual slides. Fix issues and repeat checks. Without vision check geometry and text, report unverified appearance and never claim visual review
