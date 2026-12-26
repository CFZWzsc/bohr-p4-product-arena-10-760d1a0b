"""CLI command orchestration (`survey`, `verify`, `selftest`) and standalone safe execution."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any

from .dossier_writer import DossierRenderer
from .graph_engine import GraphQueryRunner
from .ingestion import CorpusHarvester
from .ontology import RESULT_BYTE_LIMIT
from .veracity_guard import VeracityAuditor


def _load_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def cmd_survey(input_dir: Path, work_dir: Path, explicit_case: Path | None = None) -> dict[str, Any]:
    """Turn-1 read-only survey: writes ONLY /app/work/dossier.md & corpus_map.json (never pre-writes result.json)."""
    snap = CorpusHarvester().harvest(input_dir, explicit_case=explicit_case)
    dossier_path, map_path = DossierRenderer().render(snap, work_dir)
    return {
        "ok": True,
        "case_id": snap.case_id,
        "input_exists": snap.input_exists,
        "independent_paper_count": len(snap.papers),
        "passages_indexed": len(snap.passages),
        "mirrors_excluded": [m.mirror_file for m in snap.mirrors],
        "locator_mode": snap.locator_mode.value,
        "abbr_signals": len(snap.abbr_signals),
        "formula_tags": len(snap.formula_tags),
        "contract_keys": [cf.name for cf in snap.contract_fields],
        "work_outputs": [dossier_path.name, map_path.name],
    }


def cmd_verify(
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
    autofix: bool = True,
    explicit_case: Path | None = None,
) -> dict[str, Any]:
    """Final non-blocking verification, deterministic query execution, autofix, and 22KB compaction."""
    snap = CorpusHarvester().harvest(input_dir, explicit_case=explicit_case)
    if not (work_dir / "corpus_map.json").is_file():
        DossierRenderer().render(snap, work_dir)

    raw_kg = _load_json_if_exists(out_dir / "knowledge-graph.json")
    raw_res = _load_json_if_exists(out_dir / "result.json")

    runner = GraphQueryRunner()
    kg = runner.normalize_or_seed(raw_kg, snap)
    query_report = runner.execute_queries(kg, snap)
    runner.export_markdown(kg, query_report, out_dir / "graph-export.md")

    summary = VeracityAuditor().audit_and_finalize(
        snap=snap,
        kg=kg,
        query_report=query_report,
        raw_result=raw_res,
        out_dir=out_dir,
        autofix=autofix,
    )
    return summary


def run_standalone_safe(input_dir: Path, out_dir: Path, explicit_case: Path | None = None) -> dict[str, Any]:
    """Single-shot safe invocation used by three-state smoke tests (always exits 0 and writes result.json)."""
    work_dir = out_dir / "_work"
    cmd_survey(input_dir, work_dir, explicit_case=explicit_case)
    summary = cmd_verify(input_dir, work_dir, out_dir, autofix=True, explicit_case=explicit_case)
    shutil.rmtree(work_dir, ignore_errors=True)
    return summary


def _build_demo_graph_and_result() -> tuple[dict[str, Any], dict[str, Any]]:
    kg = {
        "schema_version": "scholar-weave-kg/2.0",
        "papers": [
            {
                "source_id": "biofilm_p1",
                "doi": "10.5555/bf.2025.101",
                "title": "Photothermal MXene Membranes for Marine Biofilm Suppression",
                "authors": ["Lin Wei", "Sora Takahashi"],
                "license": "CC-BY-4.0",
                "locator_mode": "jats_paragraph_id",
                "canonical_files": ["primary-material.json"],
                "mirror_files": ["primary-export.md"],
            },
            {
                "source_id": "biofilm_p2",
                "doi": "10.5555/bf.2026.204",
                "title": "Enzymatic Hydrogel Coatings Against Clinical Catheter Biofilms",
                "authors": ["Nadia Benali", "Henrik Lindholm"],
                "license": "CC-BY-4.0",
                "locator_mode": "jats_paragraph_id",
                "canonical_files": ["secondary-material.json", "secondary-publisher.xml"],
                "mirror_files": [],
            },
        ],
        "nodes": [
            {
                "id": "E01",
                "canonical_name": "Ti3C2Tx MXene-coated PVDF membrane",
                "aliases": ["MXene membrane"],
                "entity_type": "material",
                "source_id": "biofilm_p1",
                "evidence": [{"source_id": "biofilm_p1", "paragraph_id": "bp1-sec2-p1", "quote": "We fabricated Ti3C2Tx MXene-coated polyvinylidene fluoride (PVDF) membranes"}],
            },
            {
                "id": "E02",
                "canonical_name": "Confocal Laser Scanning Microscopy (paper 1 DAPI/ConA)",
                "aliases": ["CLSM"],
                "entity_type": "method",
                "source_id": "biofilm_p1",
                "evidence": [{"source_id": "biofilm_p1", "paragraph_id": "bp1-sec2-p1", "quote": "quantified biofilm thickness using Confocal Laser Scanning Microscopy (CLSM) after DAPI/ConA staining."}],
            },
            {
                "id": "E03",
                "canonical_name": "Extracellular Polymeric Substances",
                "aliases": ["EPS"],
                "entity_type": "material",
                "source_id": "biofilm_p1",
                "evidence": [{"source_id": "biofilm_p1", "paragraph_id": "bp1-sec1-p1", "quote": "Vibrio natriegens secretes Extracellular Polymeric Substances (EPS) that anchor dense biofilms."}],
            },
            {
                "id": "E04",
                "canonical_name": "Uncoated PVDF control membrane",
                "aliases": ["PVDF control"],
                "entity_type": "material",
                "source_id": "biofilm_p1",
                "evidence": [{"source_id": "biofilm_p1", "paragraph_id": "bp1-sec3-p1", "quote": "the Ti3C2Tx MXene membrane outperformed uncoated PVDF control membranes by reducing viable Vibrio natriegens biofilm biomass by 94.2%"}],
            },
            {
                "id": "E05",
                "canonical_name": "DNase-I loaded PEG hydrogel",
                "aliases": ["DNase-I PEG hydrogel"],
                "entity_type": "material",
                "source_id": "biofilm_p2",
                "evidence": [{"source_id": "biofilm_p2", "paragraph_id": "bp2-sec1-p1", "quote": "We designed a DNase-I loaded polyethylene glycol (PEG) hydrogel whose Effective Pore Size (EPS) was tuned to 145 nm"}],
            },
            {
                "id": "E06",
                "canonical_name": "Confocal Laser Scanning Microscopy (paper 2 SYTO9/PI)",
                "aliases": ["CLSM"],
                "entity_type": "method",
                "source_id": "biofilm_p2",
                "evidence": [{"source_id": "biofilm_p2", "paragraph_id": "bp2-sec2-p1", "quote": "imaged via Confocal Laser Scanning Microscopy (CLSM) using SYTO9/PI live-dead staining in phosphate-buffered saline (PBS, pH 7.4) at 37 C."}],
            },
            {
                "id": "E07",
                "canonical_name": "Effective Pore Size (145 nm)",
                "aliases": ["EPS"],
                "entity_type": "metric",
                "source_id": "biofilm_p2",
                "evidence": [{"source_id": "biofilm_p2", "paragraph_id": "bp2-sec1-p1", "quote": "whose Effective Pore Size (EPS) was tuned to 145 nm to permit sustained enzyme diffusion while blocking bacterial infiltration."}],
            },
            {
                "id": "E08",
                "canonical_name": "Blank PEG hydrogel control",
                "aliases": ["blank PEG hydrogel"],
                "entity_type": "material",
                "source_id": "biofilm_p2",
                "evidence": [{"source_id": "biofilm_p2", "paragraph_id": "bp2-sec3-p1", "quote": "the DNase-I PEG hydrogel (EPS = 145 nm) outperformed blank PEG hydrogel controls by reducing Staphylococcus epidermidis biofilm biomass by 81.6%"}],
            },
        ],
        "edges": [
            {
                "id": "R01",
                "source": "E01",
                "relation": "outperforms",
                "target": "E04",
                "conditions": "808 nm NIR 1.2 W/cm2 辐照 10 min，人工海水 22 C，n=6 流动池，生物量降幅 94.2%",
                "epistemic_status": "reported",
                "source_id": "biofilm_p1",
                "evidence": [{"source_id": "biofilm_p1", "paragraph_id": "bp1-sec3-p1", "quote": "Under 808 nm near-infrared (NIR) irradiation at 1.2 W/cm2 for 10 min, the Ti3C2Tx MXene membrane outperformed uncoated PVDF control membranes by reducing viable Vibrio natriegens biofilm biomass by 94.2% (n = 6 flow cells)"}],
            },
            {
                "id": "R02",
                "source": "E05",
                "relation": "outperforms",
                "target": "E08",
                "conditions": "37 C PBS (pH 7.4) 24 h，n=8 导管段，表皮葡萄球菌生物量降幅 81.6%，k_deg=0.071 h^-1",
                "epistemic_status": "reported",
                "source_id": "biofilm_p2",
                "evidence": [{"source_id": "biofilm_p2", "paragraph_id": "bp2-sec3-p1", "quote": "Over 24 h at 37 C (n = 8 catheter segments), the DNase-I PEG hydrogel (EPS = 145 nm) outperformed blank PEG hydrogel controls by reducing Staphylococcus epidermidis biofilm biomass by 81.6%"}],
            },
        ],
        "alias_alignments": [
            {
                "alignment_id": "A01",
                "canonical_label": "Confocal Laser Scanning Microscopy (CLSM)",
                "decision": "conservative_concept_only",
                "members": ["E02", "E06"],
                "merge_basis": "两篇论文独立给出一致英文全称 Confocal Laser Scanning Microscopy (CLSM)，仅在成像方法概念层保守对齐。",
                "scope_boundary": "第一篇采用 DAPI/ConA 染色与 22 C 人工海水，第二篇采用 SYTO9/PI 染色与 37 C PBS，物理样品与染色条件保持分离。",
                "evidence": [
                    {"source_id": "biofilm_p1", "paragraph_id": "bp1-sec2-p1", "quote": "quantified biofilm thickness using Confocal Laser Scanning Microscopy (CLSM) after DAPI/ConA staining."},
                    {"source_id": "biofilm_p2", "paragraph_id": "bp2-sec2-p1", "quote": "imaged via Confocal Laser Scanning Microscopy (CLSM) using SYTO9/PI live-dead staining in phosphate-buffered saline (PBS, pH 7.4) at 37 C."},
                ],
            }
        ],
        "conflicts": [
            {
                "conflict_id": "C01",
                "kind": "homonym",
                "items": ["E03: Extracellular Polymeric Substances (biofilm_p1)", "E07: Effective Pore Size (biofilm_p2)"],
                "reason": "两篇论文共用缩写 EPS，但在第一篇指代胞外聚合物，在第二篇指代水凝胶有效孔径（145 nm），属于典型同名异物，严禁合并。",
                "must_not_merge": True,
                "evidence": [
                    {"source_id": "biofilm_p1", "paragraph_id": "bp1-sec1-p1", "quote": "Vibrio natriegens secretes Extracellular Polymeric Substances (EPS) that anchor dense biofilms."},
                    {"source_id": "biofilm_p2", "paragraph_id": "bp2-sec1-p1", "quote": "whose Effective Pore Size (EPS) was tuned to 145 nm to permit sustained enzyme diffusion while blocking bacterial infiltration."},
                ],
            }
        ],
        "queries": [
            {
                "query_id": "Q1",
                "query": "两篇论文中哪些抗菌/抗生物膜材料在其各自对照实验中优于空白对照？",
                "query_type": "subgraph_retrieval",
                "terms": ["MXene", "DNase-I", "outperforms"],
                "answer_status": "answered",
                "result": "第一篇 Ti3C2Tx MXene 膜在 808 nm NIR 下优于未涂覆 PVDF 对照（降幅 94.2%）；第二篇 DNase-I PEG 水凝胶在 37 C 24 h 下优于空白 PEG 对照（降幅 81.6%）；两组实验条件独立不可合并。",
                "evidence": [{"source_id": "biofilm_p1", "paragraph_id": "bp1-sec3-p1", "quote": "the Ti3C2Tx MXene membrane outperformed uncoated PVDF control membranes by reducing viable Vibrio natriegens biofilm biomass by 94.2%"}],
            },
            {
                "query_id": "Q2",
                "query": "跨篇缩写 CLSM 与 EPS 分别应当保守对齐还是拆分保留冲突？",
                "query_type": "conflict_audit",
                "terms": ["CLSM", "EPS"],
                "answer_status": "answered_with_conflicts_preserved",
                "result": "CLSM 仅作方法概念层保守对齐（保留各自染色和介质差异）；EPS 为同名异物（胞外聚合物 vs 有效孔径），已拆分为 E03 与 E07 并标记 must_not_merge=true。",
                "evidence": [{"source_id": "biofilm_p2", "paragraph_id": "bp2-sec1-p1", "quote": "whose Effective Pore Size (EPS) was tuned to 145 nm"}],
            },
            {
                "query_id": "Q3",
                "query": "语料是否提供原始 3D CLSM 像素矩阵或 72 h 哺乳动物细胞毒性数据表？",
                "query_type": "boundary_check",
                "terms": ["pixel", "cytotoxicity", "72 h"],
                "answer_status": "undetermined_in_corpus",
                "result": "两篇原文均明确说明未附带原始 CLSM 像素矩阵与 72 h 细胞毒性数据表，无法推断相关数值，判定为 undetermined_in_corpus。",
                "evidence": [{"source_id": "biofilm_p2", "paragraph_id": "bp2-sec3-p2", "quote": "Long-term 72 h mammalian cell cytotoxicity assay tables and raw CLSM pixel intensity matrices were omitted from the distributed text bundle"}],
            },
        ],
    }
    res = {
        "case_id": "DEMO-BIOFILM-KG-2026",
        "status": "answered",
        "result": "已在隔离两篇来源并剔除 primary-export.md 镜像后构建双篇抗生物膜文献知识图谱，保留 CLSM 保守对齐与 EPS 同名异物拆分，执行 3 项确定性查询并产出全部可复核文件。",
        "claims": [
            {
                "text": "在 808 nm NIR 辐照条件下，Ti3C2Tx MXene 膜较未涂覆 PVDF 降低 Vibrio natriegens 生物量 94.2%。",
                "kind": "reported",
                "conditions": "808 nm, 1.2 W/cm2, 10 min, 22 C 人工海水, n=6",
                "source_id": "biofilm_p1",
                "location": "bp1-sec3-p1",
                "evidence": [{"source_id": "biofilm_p1", "paragraph_id": "bp1-sec3-p1", "quote": "the Ti3C2Tx MXene membrane outperformed uncoated PVDF control membranes by reducing viable Vibrio natriegens biofilm biomass by 94.2% (n = 6 flow cells)"}],
            }
        ],
        "evidence": [
            {"source_id": "biofilm_p1", "paragraph_id": "bp1-sec3-p1", "quote": "the Ti3C2Tx MXene membrane outperformed uncoated PVDF control membranes by reducing viable Vibrio natriegens biofilm biomass by 94.2% (n = 6 flow cells)"},
            {"source_id": "biofilm_p2", "paragraph_id": "bp2-sec3-p1", "quote": "the DNase-I PEG hydrogel (EPS = 145 nm) outperformed blank PEG hydrogel controls by reducing Staphylococcus epidermidis biofilm biomass by 81.6%"},
        ],
        "uncertainties": [
            {
                "kind": "homonym_unmerged",
                "item": "EPS",
                "detail": "biofilm_p1 中指代 Extracellular Polymeric Substances，biofilm_p2 中指代 Effective Pore Size。",
                "resolution": "已分建独立节点 E03 与 E07 并登记 conflicts.C01（must_not_merge=true）。",
            }
        ],
    }
    return kg, res


def run_full_selftest(pkg_root: Path) -> dict[str, Any]:
    """Six-scenario isolated offline selftest verifying every contract, provenance, and autofix invariant."""
    sample_dir = pkg_root / "samples" / "biofilm_kg_demo"
    checks: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="sw_selftest_") as td:
        root = Path(td)

        # T1: Full biofilm demo with real .xml JATS file
        t1_in = root / "t1_in"
        t1_work = root / "t1_work"
        t1_out = root / "t1_out"
        shutil.copytree(sample_dir, t1_in)
        jats_txt = t1_in / "secondary-publisher-jats.txt"
        if jats_txt.is_file():
            shutil.copyfile(jats_txt, t1_in / "secondary-publisher.xml")
            jats_txt.unlink()
        s1 = cmd_survey(t1_in, t1_work)
        pre_res_exists = (t1_out / "result.json").exists()
        kg1, res1 = _build_demo_graph_and_result()
        t1_out.mkdir(parents=True, exist_ok=True)
        (t1_out / "knowledge-graph.json").write_text(json.dumps(kg1, ensure_ascii=False, indent=2), encoding="utf-8")
        (t1_out / "result.json").write_text(json.dumps(res1, ensure_ascii=False, indent=2), encoding="utf-8")
        v1 = cmd_verify(t1_in, t1_work, t1_out, autofix=True)
        kg1_final = json.loads((t1_out / "knowledge-graph.json").read_text(encoding="utf-8"))
        ok_t1 = (
            not pre_res_exists
            and s1["independent_paper_count"] == 2
            and "primary-export.md" in s1["mirrors_excluded"]
            and s1["formula_tags"] >= 2
            and v1["status"] == "answered"
            and v1["query_count"] >= 3
            and v1["quote_verification"]["unverified"] == 0
            and v1["result_json_bytes"] <= RESULT_BYTE_LIMIT
            and len(kg1_final.get("incremental_update_log", [])) == 2
            and (t1_out / "graph-export.md").is_file()
            and (t1_out / "anomaly-report.json").is_file()
        )
        checks.append({"name": "T1_biofilm_full_jats_xml_and_incremental", "pass": ok_t1})

        # T2: Adversarial autofix (fake Page 1, Paper-1 DOI leaked to Paper-2, perturbed quote, nested key, stale partial)
        t2_in = t1_in
        t2_work = root / "t2_work"
        t2_out = root / "t2_out"
        t2_out.mkdir(parents=True, exist_ok=True)
        kg2, res2 = _build_demo_graph_and_result()
        kg2["papers"][1]["doi"] = "10.5555/bf.2025.101"  # Paper 1 DOI leaked onto Paper 2
        kg2["nodes"][0]["evidence"][0]["paragraph_id"] = "Page 1"  # Fabricated PDF page
        kg2["nodes"][0]["evidence"][0]["quote"] = "We fabricated Ti3C2Tx MXene coated polyvinylidene fluoride (PVDF) membranes"  # hyphen perturbation
        res2["status"] = "partial"
        res2["result"] = {"summary": "嵌套封装测试", "uncertainties": res2.pop("uncertainties")}
        (t2_out / "knowledge-graph.json").write_text(json.dumps(kg2, ensure_ascii=False, indent=2), encoding="utf-8")
        (t2_out / "result.json").write_text(json.dumps(res2, ensure_ascii=False, indent=2), encoding="utf-8")
        v2 = cmd_verify(t2_in, t2_work, t2_out, autofix=True)
        kg2_fixed = json.loads((t2_out / "knowledge-graph.json").read_text(encoding="utf-8"))
        res2_fixed = json.loads((t2_out / "result.json").read_text(encoding="utf-8"))
        ok_t2 = (
            kg2_fixed["papers"][1]["doi"] == "10.5555/bf.2026.204"
            and kg2_fixed["nodes"][0]["evidence"][0]["paragraph_id"] == "bp1-sec2-p1"
            and v2["quote_verification"]["realigned"] >= 1
            and "uncertainties" in res2_fixed
            and res2_fixed["status"] == "answered"
        )
        checks.append({"name": "T2_adversarial_autofix_doi_page_quote_status", "pass": ok_t2})

        # T3: 22KB lossless compaction test (40 KB bloated result.json -> <= 22,528 B)
        t3_work = root / "t3_work"
        t3_out = root / "t3_out"
        t3_out.mkdir(parents=True, exist_ok=True)
        kg3, res3 = _build_demo_graph_and_result()
        res3["bloat_extra"] = ["X" * 1200 for _ in range(36)]
        (t3_out / "knowledge-graph.json").write_text(json.dumps(kg3, ensure_ascii=False, indent=2), encoding="utf-8")
        (t3_out / "result.json").write_text(json.dumps(res3, ensure_ascii=False, indent=2), encoding="utf-8")
        v3 = cmd_verify(t1_in, t3_work, t3_out, autofix=True)
        res3_fixed = json.loads((t3_out / "result.json").read_text(encoding="utf-8"))
        ok_t3 = v3["result_json_bytes"] <= RESULT_BYTE_LIMIT and all(
            k in res3_fixed for k in ("case_id", "status", "result", "claims", "evidence", "uncertainties")
        )
        checks.append({"name": "T3_22kb_compaction_guard", "pass": ok_t3})

        # T4: List-typed output_contract support
        t4_in = root / "t4_in"
        t4_in.mkdir(parents=True, exist_ok=True)
        (t4_in / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "LIST-CONTRACT-01",
                    "output_contract": [
                        {"name": "case_id", "type": "string"},
                        {"name": "status", "enum": ["answered", "partial", "insufficient_evidence", "input_error"]},
                        {"name": "summary", "type": "object"},
                        {"name": "queries", "type": "array"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (t4_in / "notes.md").write_text("Ti3C2Tx membrane reduces biofilm by 94.2% under 808 nm light.\n", encoding="utf-8")
        t4_out = root / "t4_out"
        v4 = run_standalone_safe(t4_in, t4_out)
        res4 = json.loads((t4_out / "result.json").read_text(encoding="utf-8"))
        ok_t4 = v4["status"] == "answered" and all(k in res4 for k in ("case_id", "status", "summary", "queries"))
        checks.append({"name": "T4_list_typed_output_contract", "pass": ok_t4})

        # T5: Missing input directory -> input_error
        t5_out = root / "t5_out"
        v5 = run_standalone_safe(root / "nonexistent_dir", t5_out)
        ok_t5 = v5["status"] == "input_error" and (t5_out / "result.json").is_file()
        checks.append({"name": "T5_missing_input_graceful_error", "pass": ok_t5})

        # T6: Empty {} case without materials -> insufficient_evidence
        t6_in = root / "t6_in"
        t6_in.mkdir(parents=True, exist_ok=True)
        (t6_in / "case.json").write_text("{}\n", encoding="utf-8")
        t6_out = root / "t6_out"
        v6 = run_standalone_safe(t6_in, t6_out)
        ok_t6 = v6["status"] == "insufficient_evidence" and (t6_out / "result.json").is_file()
        checks.append({"name": "T6_empty_case_insufficient_evidence", "pass": ok_t6})

    passed = sum(1 for c in checks if c["pass"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks), "checks": checks}


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weave_cli", description="ScholarWeave KG CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_surv = sub.add_parser("survey", help="Read-only corpus survey -> dossier.md & corpus_map.json")
    p_surv.add_argument("--input", type=Path, required=True)
    p_surv.add_argument("--work", type=Path, required=True)

    p_ver = sub.add_parser("verify", help="Non-blocking audit, deterministic queries, autofix & compaction")
    p_ver.add_argument("--input", type=Path, required=True)
    p_ver.add_argument("--work", type=Path, required=True)
    p_ver.add_argument("--out", type=Path, required=True)
    p_ver.add_argument("--autofix", action="store_true")

    sub.add_parser("selftest", help="Run isolated 6-scenario offline self-test suite")

    args = parser.parse_args(argv)
    match args.command:
        case "survey":
            report = cmd_survey(args.input, args.work)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        case "verify":
            report = cmd_verify(args.input, args.work, args.out, autofix=bool(args.autofix))
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        case "selftest":
            pkg_root = Path(__file__).resolve().parents[1]
            report = run_full_selftest(pkg_root)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["ok"] else 1
        case _:
            return 0
