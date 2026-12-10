"""生成私人检查报告及可选的 Edge TTS 对照音频。输出目录必须是新目录。"""
import argparse
import html
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pronunciation_check import scan_text, summarize


def write_report(output, findings, samples):
    data = {"notice": "有限规则实验；不是完整中文语义分析，不判定引擎已读错。原文不修改。",
            "summary": summarize(findings), "findings": findings, "samples": samples}
    (output / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    esc = lambda value: html.escape(str(value), quote=True)
    rows = []
    for sample in samples:
        players = []
        for variant in ("original", "candidate"):
            item = sample[variant]
            player = f'<audio controls preload="none" src="{esc(item["file"])}"></audio>' if item.get("file") else esc(item.get("error", "未生成"))
            players.append(f'<div><b>{"原文" if variant == "original" else "实验纠音"}</b><p>{esc(item["text"])}</p>{player}</div>')
        rows.append(f'<article><h3>{esc(sample["term"])} · 建议 {esc(sample["reading"])}</h3><p>待人工试听：正确 / 仍错误 / 不自然。两版都读对时保留原版。</p>{"".join(players)}</article>')
    groups = {}
    for item in findings:
        groups.setdefault((item["category"], item["term"], item["suggested_reading"]), []).append(item)
    uncertain_rows = []
    for (category, term, reading), items in groups.items():
        examples = "".join(f'<li>{esc(i["source"])} 第{i["line"]}行：{esc(i["context"])}</li>' for i in items[:3])
        target_rows = uncertain_rows if category == "待判断" else rows
        target_rows.append(f'<details><summary>{esc(category)}：{esc(term)} {esc(reading)} · {len(items)}处</summary><p>{esc(items[0]["reason"])}</p><ul>{examples}</ul></details>')
    if uncertain_rows:
        rows.append('<details><summary>低优先级：字符疑点（非错误判定，可展开排查）</summary>' + ''.join(uncertain_rows) + '</details>')
    page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>朗读检查实验</title><style>body{max-width:900px;margin:40px auto;padding:0 20px;font:17px/1.7 system-ui;color:#222;background:#faf9f6}article,details{padding:18px;margin:14px 0;border:1px solid #ddd;border-radius:10px;background:white}audio{width:100%}summary{cursor:pointer}h1{font-size:28px}li{margin:12px 0}</style><h1>合成前朗读检查 · 实验</h1><p>不是误读清单。当前仅使用有限词组规则和多音字字符表，没有完整的语义判断或人名识别。所有建议均未听审；同音字候选不会自动用于正式转换。</p><p>原始 TXT 保持不变。私人正文与音频仅保存在此目录；选择生成试听时，仅对应短句发送至 Edge TTS。</p>' + "".join(rows) + '</html>'
    (output / "report.html").write_text(page, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audio", action="store_true", help="联网发送少量短句至 Edge TTS")
    parser.add_argument("--samples", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--voice", default="zh-CN-YunjianNeural")
    args = parser.parse_args()
    findings = []
    for path in args.files:
        findings.extend(scan_text(path.read_text(encoding="utf-8-sig"), path.name))
    # 禁止覆盖已有目录，包括输入目录。先读完输入再创建输出。
    args.output.mkdir(parents=True, exist_ok=False)
    samples, seen = [], set()
    for item in findings:
        if not item["candidate_context"] or item["term"] in seen:
            continue
        seen.add(item["term"])
        samples.append({"term": item["term"], "reading": item["suggested_reading"],
                        "original": {"text": item["context"]},
                        "candidate": {"text": item["candidate_context"]}})
        if len(samples) >= args.samples:
            break
    write_report(args.output, findings, samples)
    if args.audio:
        from models import EdgeTTSWrapper
        wrapper = EdgeTTSWrapper()
        for number, sample in enumerate(samples, 1):
            for variant in ("original", "candidate"):
                item = sample[variant]
                name = f"{number:02d}_{variant}.mp3"
                path = args.output / name
                try:
                    wrapper.text_to_speech(item["text"], args.voice, 0.8, 0, 100, str(path), total_timeout=35)
                    if not path.exists() or not path.stat().st_size:
                        raise RuntimeError("未返回音频")
                    item["file"] = name
                except Exception as error:
                    path.unlink(missing_ok=True)
                    item["error"] = f"生成失败：{type(error).__name__}: {error}"
                write_report(args.output, findings, samples)
                print(f"样本 {number} {variant}: {'完成' if item.get('file') else '失败'}", flush=True)
    print(f"报告：{args.output.resolve() / 'report.html'}；发现 {len(findings)} 处候选（不代表错误）")


if __name__ == "__main__":
    main()
