"""Renders concise Chinese survey dossier (/app/work/dossier.md) and machine map (/app/work/corpus_map.json)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .ontology import CorpusSnapshot, LocatorKind


def snapshot_to_dict(snap: CorpusSnapshot) -> dict[str, Any]:
    return {
        "schema_version": "scholar-weave-map/2.0",
        "case_id": snap.case_id,
        "task_instruction": snap.task_instruction,
        "input_exists": snap.input_exists,
        "case_valid": snap.case_valid,
        "has_pdf": snap.has_pdf,
        "has_jats_xml": snap.has_jats_xml,
        "locator_mode": snap.locator_mode.value,
        "allowed_statuses": list(snap.allowed_statuses),
        "root_metadata_bound_source": snap.root_metadata_bound_source,
        "contract_fields": [
            {
                "name": cf.name,
                "slot": cf.slot.value,
                "expected_path": cf.expected_path,
                "raw_spec": cf.raw_spec,
            }
            for cf in snap.contract_fields
        ],
        "papers": [
            {
                "source_id": p.source_id,
                "role": p.role,
                "doi": p.doi,
                "title": p.title,
                "authors": list(p.authors),
                "license": p.license_id,
                "manifest_hash": p.manifest_hash,
                "canonical_files": list(p.canonical_files),
                "mirror_files": list(p.mirror_files),
                "locator_mode": p.locator_mode.value,
                "passage_count": p.passage_count,
            }
            for p in snap.papers
        ],
        "mirrors": [
            {
                "mirror_file": m.mirror_file,
                "canonical_file": m.canonical_file,
                "source_id": m.source_id,
                "overlap_ratio": m.overlap_ratio,
                "counts_as_cross_paper_evidence": False,
            }
            for m in snap.mirrors
        ],
        "abbr_signals": [
            {
                "abbreviation": s.abbreviation,
                "kind": s.kind,
                "expansions_by_source": {k: list(v) for k, v in s.expansions_by_source.items()},
                "guidance": s.guidance,
            }
            for s in snap.abbr_signals
        ],
        "formula_tags": [
            {
                "source_id": f.source_id,
                "file_name": f.file_name,
                "paragraph_id": f.paragraph_id,
                "raw_markup": f.raw_markup,
                "plain_text": f.plain_text,
            }
            for f in snap.formula_tags
        ],
        "files_read": list(snap.files_read),
        "unreadable_files": list(snap.unreadable_files),
        "notes": list(snap.notes),
        "passages": [
            {
                "source_id": p.source_id,
                "file_name": p.file_name,
                "paragraph_id": p.paragraph_id,
                "section": p.section,
                "locator_mode": p.locator_mode.value,
                "has_formula_hint": p.has_formula_hint,
                "has_cited_cue": p.has_cited_cue,
                "has_condition_cue": p.has_condition_cue,
                "text": p.text,
            }
            for p in snap.passages
        ],
    }


class DossierRenderer:
    """Writes /app/work/dossier.md and /app/work/corpus_map.json without touching /app/output/result.json."""

    def render(self, snap: CorpusSnapshot, work_dir: Path) -> tuple[Path, Path]:
        work_dir.mkdir(parents=True, exist_ok=True)
        map_path = work_dir / "corpus_map.json"
        dossier_path = work_dir / "dossier.md"

        payload = snapshot_to_dict(snap)
        map_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        lines: list[str] = [
            f"# 语料勘测卷宗 — `{snap.case_id}`",
            "",
            "## 1. 运行时契约与定位规范",
            f"- **案例标识 (`case_id`)**：`{snap.case_id}`",
            f"- **独立论文数**：`{len(snap.papers)}`（可读段落总数：`{len(snap.passages)}`）",
            f"- **定位制式 (`locator_mode`)**：`{snap.locator_mode.value}`"
            + ("（含真实 PDF，引用真实 `[Page N]`）" if snap.has_pdf else "（**无 PDF 文件：严禁编造 `Page 1` 或 `第1页`，仅使用真实 JATS/文本 `paragraph_id`**）"),
            f"- **允许 `status` 枚举**：`{' | '.join(snap.allowed_statuses)}`",
            f"- **必填顶层契约根键 ({len(snap.contract_fields)})**："
            + (", ".join(f"`{cf.name}`({cf.slot.value})" for cf in snap.contract_fields) if snap.contract_fields else "（未声明，默认保留 `case_id`/`status`/`result`/`claims`/`evidence`/`uncertainties`）"),
        ]
        if snap.task_instruction:
            lines.append(f"- **任务指令摘要**：{snap.task_instruction[:500]}")
        if snap.root_metadata_bound_source:
            lines.append(
                f"- **来源隔离提醒**：`corpus-manifest.json` 根级 `doi`/`title`/`authors` 严格归属 `{snap.root_metadata_bound_source}`，严禁复制到后续论文。"
            )
        lines.append("")

        lines.append("## 2. 独立论文清册与同篇镜像剔除")
        if snap.papers:
            lines.append("| `source_id` | 角色 | DOI | 作者 | 许可 | 标题 | 规范文件 | 已剔除同篇镜像 | 段落数 |")
            lines.append("|---|---|---|---|---|---|---|---|---:|")
            for p in snap.papers:
                canon_str = ", ".join(p.canonical_files) or "-"
                mir_str = ", ".join(p.mirror_files) or "-"
                auth_str = ", ".join(p.authors) or "-"
                lines.append(
                    f"| `{p.source_id}` | {p.role} | `{p.doi or '-'}` | {auth_str} | `{p.license_id or '-'}` | {p.title or '-'} | {canon_str} | {mir_str} | {p.passage_count} |"
                )
        else:
            lines.append("- 未检测到可读论文材料。")
        if snap.mirrors:
            lines.append("")
            for m in snap.mirrors:
                lines.append(
                    f"- **已剔除镜像**：`{m.mirror_file}` 与 `{m.canonical_file}`（`{m.source_id}`）内容指纹重合 `{m.overlap_ratio}`，不计跨篇独立证据。"
                )
        lines.append("")

        lines.append("## 3. 跨篇缩写信号（保守对齐 vs 同名异物预警）")
        if snap.abbr_signals:
            for sig in snap.abbr_signals:
                tag = "同名异物预警（禁止合并）" if sig.kind == "homonym_collision" else "跨篇一致概念候选（仅保守概念对齐）"
                detail = "；".join(f"`{sid}`: {' / '.join(exps)}" for sid, exps in sig.expansions_by_source.items())
                lines.append(f"- **`{sig.abbreviation}` — {tag}**：{detail}。{sig.guidance}")
        else:
            lines.append("- 未自动检测到跨篇共享缩写，请结合原文人工复核跨篇概念与冲突。")
        lines.append("")

        if snap.formula_tags:
            lines.append("## 4. JATS XML 原始公式核验摘录")
            for ft in snap.formula_tags[:16]:
                lines.append(
                    f"- `{ft.source_id}` / `{ft.paragraph_id}`（`{ft.file_name}`）：`{ft.plain_text}` | 原始标记：`{ft.raw_markup}`"
                )
            lines.append("")

        if snap.unreadable_files or snap.notes:
            lines.append("## 5. 异常与不可读边界提示")
            for uf in snap.unreadable_files:
                lines.append(f"- 不可读文件：`{uf}`")
            for nt in snap.notes:
                lines.append(f"- {nt}")
            lines.append("")

        lines.append("## 6. 原文逐段取证表（所有 `quote` 必须从此逐字原样截取）")
        char_budget = 14_000
        used_chars = 0
        truncated = 0
        for p in snap.passages:
            cues = []
            if p.has_cited_cue:
                cues.append("含前人引述线索")
            if p.has_condition_cue:
                cues.append("含实验条件/数值")
            if p.has_formula_hint:
                cues.append("含公式/符号")
            cue_str = f" [{'、'.join(cues)}]" if cues else ""
            entry = f"- **`{p.source_id}` | `{p.paragraph_id}`** ({p.section}, `{p.file_name}`){cue_str}: {p.text}"
            if used_chars + len(entry) > char_budget:
                truncated += 1
                continue
            lines.append(entry)
            used_chars += len(entry)
        if truncated:
            lines.append(f"- *（其余 {truncated} 段因篇幅折叠，完整段落见 `/app/work/corpus_map.json`）*")
        else:
            lines.append(f"- *（以上已完整列出全部 {len(snap.passages)} 个可读段落，无需再读 `corpus_map.json` 或任何脚本源码。）*")
        lines.append("")
        lines.append("## 7. 下一步直写提示（请立刻使用 `write_file`，勿再执行 `cat`/`ls`/`python3 -c`）")
        lines.append(
            "1. 立即用 `write_file` 写入 `/app/output/knowledge-graph.json`（8 个顶层键见 SKILL.md 第 3 步）。"
        )
        lines.append(
            "2. 立即用 `write_file` 写入 `/app/output/result.json`（顶层含 `case_id` 与全部契约根键，正文自然中文、引文逐字锚定，体积 `<= 22,528 B`）。"
        )
        lines.append(
            "3. 运行 `python3 -B /skills/weekly-skill/scripts/weave_cli.py verify --input /input --work /app/work --out /app/output --autofix` 终审收官。"
        )

        dossier_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return dossier_path, map_path
