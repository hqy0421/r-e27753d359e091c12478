"use strict";

const byId = (id) => document.getElementById(id);
const verdicts = {
    supported: "得到支持", refuted: "存在反证", conflicting: "证据冲突", unsupported: "未获支持"
};
const relations = { support: "支持", refute: "反证", context: "背景证据" };
const reasons = {
    population_mismatch: "人群不同", intervention_mismatch: "干预不同", comparator_mismatch: "对照不同",
    outcome_mismatch: "观察指标不同", method_mismatch: "研究方法不同", dimension_mismatch: "效应量纲不同",
    outside_current_retrieval: "超出本次检索", unverified_quote: "引文无法核回原文"
};
const scopeFields = {
    population: ["人群", "adult", { adult: "成人步道", school: "学校步道", plaza: "广场" }],
    intervention: ["干预", "canopy", { canopy: "遮阴" }],
    comparator: ["对照", "open", { open: "开放路段" }],
    outcome: ["指标", "surface-cooling", { "surface-cooling": "午间路表降温", "evening-cooling": "傍晚降温", dampness: "地面湿润率", noise: "噪声变化" }],
    method: ["研究方法", "paired-field", { "paired-field": "配对测量", observational: "观察研究" }],
    unit: ["单位", "c", { c: "°C 温差", f: "°F 温差", pp: "百分点", ratio: "相对变化比例", percent: "相对变化百分比" }],
    threshold: ["最低效应", "2"]
};
let manuscript = null;
let editions = {};

function node(tag, text) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    return el;
}

function field(name, caption, initial, choices) {
    const label = node("label", caption);
    const input = node(choices ? "select" : "input");
    input.name = name;
    input.required = true;
    if (choices) {
        for (const [value, labelText] of Object.entries(choices)) {
            const option = node("option", labelText);
            option.value = value;
            input.append(option);
        }
    }
    input.value = initial;
    label.append(input);
    return label;
}

async function request(url, data) {
    const opts = data === undefined ? {} : {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data)
    };
    const response = await fetch(url, opts);
    const body = await response.json();
    if (!response.ok) throw new Error(body.error);
    return body;
}

function onSubmit(form, action) {
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = form.querySelector("button");
        button.disabled = true;
        try {
            await action(new FormData(form));
            byId("status").textContent = manuscript ? "文稿编号 " + manuscript.id : "";
        } catch (error) {
            byId("status").textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
}

function update(doc) {
    manuscript = doc;
    byId("workspace").hidden = false;
    byId("reference").value = doc.id;
    byId("claims").replaceChildren(...doc.claims.map(claimCard));
}

function actionUrl(claim, action) {
    return "/api/manuscripts/" + manuscript.id + "/claims/" + claim.key + "/" + action;
}

function scopeForm(claim) {
    const form = node("form");
    const layout = node("div");
    layout.className = "layout";
    for (const [name, [caption, initial, choices]] of Object.entries(scopeFields)) {
        layout.append(field(name, caption, claim.scope?.[name] ?? initial, choices));
    }
    form.append(layout, node("button", "保存核验范围"));
    onSubmit(form, async (data) => update(await request(actionUrl(claim, "scope"), {
        ...Object.fromEntries(data), revision: manuscript.revision
    })));
    return form;
}

function checkForm(claim) {
    const form = node("form");
    const layout = node("div");
    layout.className = "layout";
    for (const [study, published] of Object.entries(editions)) {
        const choices = Object.fromEntries([["latest", "最新"], ...published.map((id) => [id, id])]);
        const used = claim.run?.editions[study];
        layout.append(field(study, study + " 版次", used === published.at(-1) ? "latest" : used ?? "latest", choices));
    }
    form.append(layout, node("button", "检索并核验证据"));
    onSubmit(form, async (data) => {
        const pins = Object.fromEntries([...data].filter(([, edition]) => edition !== "latest"));
        update(await request(actionUrl(claim, "check"), { pins, revision: manuscript.revision }));
    });
    return form;
}

function reviewForm(claim) {
    const run = claim.run;
    const form = node("form");
    form.append(node("h4", "核验结果 · " + verdicts[run.recommendation]));
    if (run.abstention) form.append(node("p", "当前候选中没有与声明范围和量纲同时匹配的证据。"));
    const candidates = node("fieldset");
    candidates.append(node("legend", "纳入审阅记录的引文"));
    const list = node("ul");
    for (const candidate of run.candidates) {
        const citation = candidate.citation;
        const row = node("li");
        const label = node("label");
        const check = node("input");
        check.type = "checkbox";
        check.name = "citations";
        check.value = candidate.key;
        label.append(check, document.createTextNode(" " + relations[candidate.relation] + " · " +
            citation.title + " · " + citation.edition + " · " + citation.quote));
        row.append(label);
        if (candidate.reasons.length) row.append(node("small", "（" + candidate.reasons.map(reason => reasons[reason]).join("、") + "）"));
        const excerpt = node("details");
        excerpt.append(node("summary", "查看原文与位置"), node("p", citation.passage),
                       node("small", citation.key + " [" + citation.start + ", " + citation.end + ")"));
        row.append(excerpt);
        list.append(row);
    }
    candidates.append(list);
    form.append(candidates);
    for (const rejected of run.rejected) {
        form.append(node("p", rejected.key + " · " + reasons[rejected.reason]));
    }
    form.append(field("verdict", "人工裁决", run.recommendation, verdicts), field("reason", "裁决理由", ""));
    form.append(node("button", "保存人工审阅"));
    onSubmit(form, async (data) => {
        const result = await request(actionUrl(claim, "review"), {
            revision: manuscript.revision, run_id: run.id, verdict: data.get("verdict"),
            reason: data.get("reason"), citations: data.getAll("citations")
        });
        update(result.manuscript);
    });
    return form;
}

function claimCard(claim) {
    const card = node("article");
    card.append(node("h3", claim.text), node("p", "文稿字符 [" + claim.start + ", " + claim.end + ")"),
                scopeForm(claim));
    if (claim.scope) card.append(checkForm(claim));
    if (claim.run) card.append(reviewForm(claim));
    if (claim.review_id) {
        const link = node("a", "下载人工审阅记录");
        link.href = "/api/reviews/" + claim.review_id + "/export";
        card.append(link);
    }
    return card;
}

onSubmit(byId("source-form"), async (data) => {
    editions = await request("/api/editions");
    update(await request("/api/manuscripts", { source: data.get("source") }));
});
onSubmit(byId("resume-form"), async (data) => {
    editions = await request("/api/editions");
    const doc = await request("/api/manuscripts/" + encodeURIComponent(data.get("reference").trim()));
    byId("source").value = doc.source;
    update(doc);
});

// -- Correction impact list -------------------------------------------------

const impactBadgeClass = {
    unchanged: "badge badge-ok",
    moved: "badge badge-warn",
    basis_changed: "badge badge-block",
    manual_location: "badge badge-block",
};

function impactText(label, value) {
    const line = node("p");
    const strong = node("strong", label + "：");
    line.append(strong, document.createTextNode(value ?? ""));
    return line;
}

function impactCitationLine(citation) {
    const line = node("p", citation.key + " [" + citation.start + ", " + citation.end + ") · 效应 " +
        citation.effect + " " + citation.unit + " · " + citation.quote);
    return line;
}

function renderImpact(report) {
    const host = byId("impact-report");
    host.replaceChildren();
    const summary = report.summary;
    const summaryLine = node("p", "扫描已发审阅 " + summary.reviews_scanned + " 份，命中原审引文 " +
        summary.items_total + " 条：结论依据改变 " + summary.basis_changed_citations +
        "、仅位置变动 " + summary.moved_citations + "、原文一致 " + summary.unchanged_citations +
        "、待人工定位 " + summary.manual_location_citations + "。");
    host.append(summaryLine);

    if (summary.claims_to_recheck.length) {
        const queue = node("div");
        queue.className = "impact-queue";
        queue.append(node("h4", "需要重新核对的已审声明（" + summary.claims_to_recheck.length + "）"));
        const ul = node("ul");
        for (const claim of summary.claims_to_recheck) {
            const li = node("li");
            li.append(node("strong", claim.claim_key + " · " + claim.claim_text));
            li.append(node("small", " 涉及审阅：" + claim.review_ids.map((id) => id.slice(0, 8)).join("、")));
            ul.append(li);
        }
        queue.append(ul);
        host.append(queue);
    }

    const list = node("ul");
    list.className = "impact-items";
    for (const item of report.items) {
        const card = node("li");
        card.className = "impact-item impact-" + item.disposition;
        const head = node("div");
        head.className = "impact-head";
        const badge = node("span", item.disposition_label);
        badge.className = impactBadgeClass[item.disposition] || "badge";
        head.append(badge, node("span", "审阅 " + item.review_id.slice(0, 8) +
            " · 裁决 " + (verdicts[item.verdict] || item.verdict)));
        const exportLink = node("a", "回看原审阅记录（含原引文与版次）");
        exportLink.href = item.review_export_url;
        exportLink.target = "_blank";
        head.append(exportLink);
        card.append(head);

        card.append(impactText("被更正行", item.correction.study + "/" + item.correction.edition +
            "/" + item.correction.row + "（" + item.correction.id + "）"));
        if (item.effect_change) {
            card.append(impactText("改写效应值", item.effect_change.old_effect + " → " +
                item.effect_change.new_effect + " " + (item.effect_change.new_unit || "")));
        } else {
            const oldValue = item.correction.old_effect ?? "—";
            card.append(impactText("改写效应值", oldValue + " → " +
                item.correction.new_effect + " " + (item.correction.unit || "")));
        }
        card.append(impactText("声明", item.claim.text));
        const original = node("details");
        original.open = item.requires_recheck;
        original.append(node("summary", "原审阅具体引文（" + item.original_citation.key + "）"));
        original.append(impactCitationLine(item.original_citation));
        original.append(node("small", "原文段落 SHA-256：" + item.original_citation.passage_sha256));
        card.append(original);

        if (item.original_relation && item.new_relation && item.original_relation !== item.new_relation) {
            card.append(impactText("范围核验关系变化", relations[item.original_relation] + " → " +
                relations[item.new_relation] + "（更正后重算）"));
        } else if (item.new_relation) {
            card.append(impactText("更正后范围核验关系", relations[item.new_relation]));
        }

        if (item.reanchored && item.disposition !== "unchanged") {
            const re = node("details");
            re.append(node("summary", "更正后定位（" + item.reanchored.key + " [" +
                item.reanchored.start + ", " + item.reanchored.end + ")）"));
            re.append(impactCitationLine(item.reanchored));
            card.append(re);
        }
        if (item.ambiguous_matches && item.ambiguous_matches.length) {
            const amb = node("div");
            amb.className = "impact-ambiguous";
            amb.append(node("p", "在更正后原文中找到 " + item.ambiguous_matches.length +
                " 处无法唯一区分的引文位置，须人工定位："));
            for (const candidate of item.ambiguous_matches) {
                amb.append(impactCitationLine(candidate));
            }
            card.append(amb);
        }
        card.append(node("p", item.requires_recheck
            ? "该引文已不能作为新签审依据；请按更正后原文重新检索核验。已发审阅仍可经上方链接按原引用回看。"
            : "引文文字与含义未变（仅位置可能移动），仍可作为已审依据，建议在记录中补登新位置。"));
        list.append(card);
    }
    host.append(list);
}

async function readJsonFile(input) {
    const file = input.files[0];
    if (!file) throw new Error("请选择 JSON 文件");
    return JSON.parse(await file.text());
}

byId("impact-package-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const status = byId("status");
    status.textContent = "正在分析更正包…";
    try {
        const corpusData = await readJsonFile(byId("impact-corpus-file"));
        const noticesData = await readJsonFile(byId("impact-notices-file"));
        const corrections = Array.isArray(noticesData)
            ? noticesData
            : (noticesData.corrections || noticesData.notices || [noticesData]);
        const report = await request("/api/impact", { corpus: corpusData, corrections });
        renderImpact(report);
        status.textContent = "更正影响清单已生成";
    } catch (error) {
        status.textContent = error.message;
    }
});

byId("impact-server-btn").addEventListener("click", async () => {
    const status = byId("status");
    status.textContent = "正在读取服务端更正记录…";
    try {
        renderImpact(await request("/api/impact"));
        status.textContent = "已载入服务端更正影响清单";
    } catch (error) {
        status.textContent = error.message;
    }
});
