---
name: domain-consult
description: "Answer codec, video-processing, or hardware protocol questions from evidence. Use a domain expert when requested or when specialist judgment is needed."
user-invocable: true
---

## Answer the question

Answer routine questions directly, including when the user invokes this skill by name. Start with the relevant project specification, verified findings, or source excerpts already in the conversation. Cite the file and section or the standard and clause that supports the answer. Identify any project assumptions that affect the result.

If a specific fact is missing, look it up in the applicable source. For bundled codec or video-processing references, use `{plugin_root}/domain-packages/video-codec/manifest.json` or `{plugin_root}/domain-packages/video-processing/manifest.json`. Each manifest indexes topics under `knowledge_base.contents`. Read the matching entry under `knowledge_base.path`, resolved from the plugin root. For exact conformance claims, verify the applicable revision, profile, and clause in the normative source.

## Request specialist input

Delegate when the user asks for a specialist or an independent review. Otherwise delegate when a concrete conflict remains after checking the relevant evidence, or when a complex design decision would benefit from specialist judgment. A question spanning two domains can still have one direct answer.

Select the expert who owns the unresolved question. For a cross-block dependency, the codec chief can review the interaction. Use multiple experts only for separate questions that each need a specialist or for independent assessments the user requested. Follow `{plugin_root}/runtime/model-selection.md` when dispatching.

Pass the unresolved question and applicable design constraints. Include the relevant excerpt or established fact with its source and section so the expert can build on it. For independent review, provide the original inputs and specify the claim to verify. Check a project-defined parameter against the project specification. Bring in a standard when the claim concerns conformance. Report the findings that address the question, with their sources and any unresolved disagreement.

| Question or review scope | Expert |
|---|---|
| Entropy coding, CABAC, CAVLC, NAL, DPB | `vcodec-syntax-entropy-expert` |
| Intra prediction, reference samples, angular modes | `vcodec-intra-pred-expert` |
| Motion estimation, search algorithms, MV prediction | `vcodec-me-expert` |
| Motion compensation, sub-pel interpolation, weighted prediction | `vcodec-mc-expert` |
| Transform, quantization, RDOQ, fixed-point precision | `vcodec-transform-quant-expert` |
| Deblocking filter, SAO, reconstruction | `vcodec-filter-recon-expert` |
| Cross-block dependency or codec block interaction review | `vcodec-chief-standard-expert` |
| Codec hardware architecture, datapath width, SRAM organization | `vcodec-architecture-expert` |
| Codec performance, cycles per block, memory bandwidth | `video-processing-expert` |
| Color space conversion and V4L2 storage layout (FOURCC, pixelformat, bytesperline, sizeimage, single-planar, multi-planar, NV12M) | `vproc-color-format-expert` |
| Spatial or temporal noise reduction | `vproc-denoise-expert` |
| HDR, tone mapping, scaling, ISP pipelines | `vproc-image-processing-expert` |
| AXI, AHB, APB, PCIe, USB, Ethernet, handshake timing | `protocol-checker` |
