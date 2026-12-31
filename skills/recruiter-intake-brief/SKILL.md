---
name: recruiter-intake-brief
description: Prepare a draft job order from hiring-manager notes. Use for recruiter intake when confirmed requirements, preferences, and open questions must be grounded in the buyer's brief.
metadata:
  version: "0.1.0"
---

# Prepare a recruiter intake brief

Read the buyer's brief and its acceptance criteria. Produce a draft job order that a recruiter can review before using it.

1. Record the role and its stated purpose. Preserve the location, schedule, employment type, compensation, and start date when the brief supplies them.
2. List required qualifications and preferences separately. Use the source language to decide which belongs in each list.
3. Put missing or conflicting details under **Open questions**. Ask a concrete question that would resolve each material gap. Preserve both statements when they conflict.
4. Check each concrete claim against the notes. Remove unsupported values. If the source gives a range or a conditional answer, keep that qualification.
5. Return a plain-text brief with **Role and logistics**, **Requirements**, **Preferences**, and **Open questions** headings.

For file exchange, use the buyer's exported task ID and place the brief in the result's `output` field. Identify the actual agent and model version. Use `null` for unrecorded cost or elapsed time. Read the [rubric and format](skillfolio.json) and the [sample result](examples/result.json) for a complete example.

The pilot uses fictional hiring-manager notes. Deliver a job order for recruiter review and leave the buyer's approval decision to the recruiter.
