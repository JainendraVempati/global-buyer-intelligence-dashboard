const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];

let currentMode = "recruitment";
let currentLeadView = "ALL";
let poller = null;
let dashboardCache = null;
let jobsCache = [];
let leadsCache = [];
const selectedJobIds = new Set();
const selectedLeadIds = new Set();

const esc = (v) =>
  String(v ?? "—").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[c]));

function toList(v) {
  if (Array.isArray(v)) return v.map((x) => String(x ?? "").trim()).filter(Boolean);
  if (typeof v === "string") {
    const trimmed = v.trim();
    if (!trimmed || ["null", "none", "[]", "n/a"].includes(trimmed.toLowerCase())) return [];
    if (trimmed.startsWith("[")) {
      try {
        const parsed = JSON.parse(trimmed);
        if (Array.isArray(parsed)) return parsed.map((x) => String(x ?? "").trim()).filter(Boolean);
      } catch {}
    }
    return [trimmed];
  }
  return v ? [String(v)] : [];
}

function listText(v, fallback = "—") {
  const arr = toList(v);
  return arr.length ? arr.join(", ") : fallback;
}

function sanitizeHref(url) {
  if (!url) return null;
  const raw = String(url).trim();
  if (/^https?:\/\//i.test(raw)) return raw;
  if (/^www\./i.test(raw) || /^[a-z0-9.-]+\.[a-z]{2,}/i.test(raw)) return "https://" + raw;
  return null;
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), 3000);
}

const PAGE_LABELS = {
  overview: "Overview",
  search: "Search studio",
  jobs: "Job requirements",
  leads: "Business leads",
  recruiters: "Recruiter directory",
  contacts: "Business contacts",
  candidates: "Candidate marketing",
  posts: "Source library",
  validation: "Match validator",
  activity: "Activity & pipeline",
  "search-history": "Search history",
  "my-activity": "My activity",
  "email-center": "Email center",
};

const LEAD_VIEW_TITLES = {
  ALL: {
    crumb: "All business leads",
    heading: 'Business <span class="accent">leads.</span>',
    sub: "All qualified buyers, sellers, distributors, and retailers extracted from B2B searches.",
  },
  BUYER: {
    crumb: "B2B Buyers",
    heading: 'B2B <span class="accent">Buyers.</span>',
    sub: "Importers, purchasing teams, and businesses actively sourcing products.",
  },
  SELLER: {
    crumb: "B2B Sellers",
    heading: 'B2B <span class="accent">Sellers.</span>',
    sub: "Manufacturers, exporters, and suppliers offering commercial products.",
  },
  DISTRIBUTORS_RETAILERS: {
    crumb: "Distributors & Retailers",
    heading: 'Distributors &amp; <span class="accent">Retailers.</span>',
    sub: "Wholesale distributors, retail store owners, and commercial resellers.",
  },
};

function setLeadView(view) {
  currentLeadView = view || "ALL";
  const meta = LEAD_VIEW_TITLES[currentLeadView] || LEAD_VIEW_TITLES.ALL;
  $("#leadsHeading").innerHTML = meta.heading;
  $("#leadsSubheading").textContent = meta.sub;
  $$(".seg-tab").forEach((t) => t.classList.toggle("active", t.dataset.leadTab === currentLeadView));
  $$(".nav-item[data-lead-view]").forEach((n) => n.classList.toggle("active", n.dataset.leadView === currentLeadView));
  $("#crumb").textContent = meta.crumb;
}

function nav(page, leadView = null) {
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === `page-${page}`));
  $$(".nav-item").forEach((n) => {
    if (page === "leads") {
      const targetView = leadView || currentLeadView;
      n.classList.toggle("active", n.dataset.page === "leads" && n.dataset.leadView === targetView);
    } else {
      n.classList.toggle("active", n.dataset.page === page);
    }
  });
  $("#crumb").textContent = PAGE_LABELS[page] || page;
  $("#sidebar").classList.remove("open");
  if (page === "jobs") loadJobs();
  if (page === "leads") {
    setLeadView(leadView || currentLeadView);
    loadLeads();
  }
  if (page === "recruiters") loadRecruiters();
  if (page === "contacts") loadContacts();
  if (page === "candidates") loadCandidates();
  if (page === "posts") loadPosts();
  if (page === "validation") loadValidation();
  if (page === "activity") loadStatus();
  if (page === "search-history") loadSearchHistory();
  if (page === "my-activity") loadMyActivity();
  if (page === "email-center") loadEmailCenter();
}

$$(".nav-item").forEach((b) =>
  b.addEventListener("click", () => nav(b.dataset.page, b.dataset.leadView || null))
);
$$(".seg-tab").forEach((t) =>
  t.addEventListener("click", () => {
    setLeadView(t.dataset.leadTab);
    loadLeads();
  })
);
$$("[data-go]").forEach((b) => b.addEventListener("click", () => nav(b.dataset.go, b.dataset.leadView || null)));
$("#mobileMenu").onclick = () => $("#sidebar").classList.add("open");
$("#closeSidebar").onclick = () => $("#sidebar").classList.remove("open");
$("#refreshBtn").onclick = () => {
  loadDashboard();
  toast("Workspace data refreshed");
};

async function api(url, opts = {}) {
  const method = (opts.method || "GET").toUpperCase();
  const headers = new Headers(opts.headers || {});
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    const csrf = getCookie("recruitiq_csrf");
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }
  const r = await fetch(url, { ...opts, credentials: "same-origin", headers });
  if (r.status === 401) {
    window.location.replace("/login");
    throw new Error("Authentication required");
  }
  let d;
  try {
    d = await r.json();
  } catch {
    d = { detail: "Unexpected server response" };
  }
  if (!r.ok) throw new Error(d.detail || "Request failed");
  return d;
}

function roleBadgeInfo(role, buyerStatus = null) {
  const r = String(role || "UNKNOWN").toUpperCase();
  const bs = String(buyerStatus || "").toUpperCase();
  if (r === "BUYER") {
    if (bs === "CONFIRMED_BUYER") return { label: "Confirmed Buyer", shortLabel: "Confirmed Buyer", cls: "buyer" };
    if (bs === "POTENTIAL_BUYER") return { label: "Potential Buyer", shortLabel: "Potential Buyer", cls: "buyer" };
    return { label: "Buyer", shortLabel: "Buyer", cls: "buyer" };
  }
  if (r === "SELLER") return { label: "Seller / Supplier", shortLabel: "Seller", cls: "seller" };
  if (r === "BOTH") return { label: "Buyer & Seller", shortLabel: "Both", cls: "both" };
  return { label: "Role Unverified", shortLabel: "Unverified", cls: "neutral" };
}

function formatWorkMode(j) {
  if (j.work_mode_label) return j.work_mode_label;
  const raw = String(j.work_mode || "").toUpperCase();
  if (raw === "REMOTE") return "Remote";
  if (raw === "HYBRID") return "Hybrid";
  if (raw === "ONSITE") return "Onsite";
  return null;
}

async function loadDashboard() {
  try {
    const d = await api("/api/dashboard");
    dashboardCache = d;
    const c = d.counts || {};
    $("#countJobs").textContent = c.job_requirements ?? 0;
    $("#countLeads").textContent = c.business_leads ?? 0;
    $("#countLeadsMeta").textContent = `${c.buyers_count ?? 0} buyers · ${c.sellers_count ?? 0} sellers`;
    $("#countContactsAll").textContent = (c.recruiters ?? 0) + (c.business_contacts ?? 0);
    $("#countContactsMeta").textContent = `${c.recruiters ?? 0} recruiters · ${c.business_contacts ?? 0} B2B`;
    $("#countCandidates").textContent = c.candidate_marketing ?? 0;
    $("#countSources").textContent = c.post_sources ?? 0;
    $("#lastUpdated").textContent =
      "Updated " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

    $("#recentJobs").innerHTML = d.recent_jobs && d.recent_jobs.length
      ? d.recent_jobs
          .map((j) => {
            const tags = [...toList(j.contract_type), ...toList(j.employment_arrangement)].slice(0, 2);
            return `
              <div class="recent-row" data-job="${j.id}">
                <div class="job-avatar">${esc((j.job_title || "J").slice(0, 1).toUpperCase())}</div>
                <div class="recent-main">
                  <b>${esc(j.job_title || "Untitled requirement")}</b>
                  <small>${esc(j.company_name || "Company not specified")} · ${esc(listText(j.location, j.country || "Location not specified"))}</small>
                </div>
                <div class="recent-meta">
                  <b>${esc(tags.length ? tags.join(" · ") : "Unspecified")}</b>
                  <small>${j.recruiter_count || 0} contact(s)</small>
                </div>
              </div>`;
          })
          .join("")
      : `<div class="empty">No job requirements found yet.</div>`;

    $("#recentLeads").innerHTML = d.recent_leads && d.recent_leads.length
      ? d.recent_leads
          .map((l) => {
            const rb = roleBadgeInfo(l.business_role);
            return `
              <div class="recent-row" data-lead="${l.id}">
                <div class="job-avatar lead-avatar">${esc((l.business_name || l.business_category || "B").slice(0, 1).toUpperCase())}</div>
                <div class="recent-main">
                  <b>${esc(l.business_name || l.business_category || "Business lead")}</b>
                  <small>${esc(l.business_type || l.business_category || "B2B")} · ${esc(listText(l.location, l.country || "Location not specified"))}</small>
                </div>
                <div class="recent-meta">
                  <span class="role-pill ${rb.cls}">${esc(rb.shortLabel)}</span>
                  <small>${l.contact_count || 0} contact(s)</small>
                </div>
              </div>`;
          })
          .join("")
      : `<div class="empty">No B2B business leads yet. Run a B2B search to populate leads.</div>`;

    $$("[data-job]").forEach((el) => (el.onclick = () => showJob(el.dataset.job)));
    $$("[data-lead]").forEach((el) => (el.onclick = () => showLead(el.dataset.lead)));

    $("#engineStatus").textContent = "Local API connected · database ready";
    $("#dbState").textContent = "Connected";
    $("#topStatus").textContent = "System ready";
    loadStatus();
  } catch (e) {
    $("#engineStatus").textContent = "API unavailable";
    $("#topStatus").textContent = "API offline";
    toast(e.message);
  }
}

function renderTable(id, rows, cols, empty, colspan = 6) {
  $(id).innerHTML = rows.length
    ? rows.map((row) => `<tr>${cols(row)}</tr>`).join("")
    : `<tr><td colspan="${colspan}" class="empty">${empty}</td></tr>`;
}

// ============================================================
// JOB REQUIREMENTS (COMPACT CARDS + DETAIL MODAL)
// ============================================================

function renderJobCard(j) {
  const contracts = toList(j.contract_type);
  const arrangements = toList(j.employment_arrangement);
  const workMode = formatWorkMode(j);
  const skills = toList(j.required_skills);
  const visibleSkills = skills.slice(0, 5);
  const extraSkills = Math.max(0, skills.length - visibleSkills.length);
  const locations = listText(j.location, j.country || "Location not specified");
  const company = j.company_name || j.vendor_name || j.client_name || "Company not specified";
  const recruiterLabel = j.primary_recruiter_name
    ? j.primary_recruiter_name
    : toList(j.primary_recruiter_email)[0] || (j.recruiter_count ? `${j.recruiter_count} contact(s)` : "No recruiter extracted");
  const checked = selectedJobIds.has(j.id);

  return `
    <article class="intel-card ${checked ? "selected" : ""}" data-job-card="${j.id}">
      <div class="intel-card-top">
        <div class="badge-group">
          ${contracts.map((c) => `<span class="pill blue-pill">${esc(c)}</span>`).join("")}
          ${arrangements.map((a) => `<span class="pill slate-pill">${esc(a)}</span>`).join("")}
          ${workMode ? `<span class="pill teal-pill">${esc(workMode)}</span>` : ""}
          ${!contracts.length && !arrangements.length && !workMode ? `<span class="pill">Not specified</span>` : ""}
        </div>
        <div class="card-top-right">
          <span class="posted-date">${esc(j.date_text ? `Posted ${j.date_text.replace(/[•·]+$/g, "").trim()}` : "Date unknown")}</span>
          <label class="card-check" title="Select for CSV export">
            <input type="checkbox" class="job-select" data-job-id="${j.id}" ${checked ? "checked" : ""}>
          </label>
        </div>
      </div>

      <div class="intel-card-head">
        <h3>${esc(j.job_title || "Untitled requirement")}</h3>
        <div class="intel-sub">${esc(company)}</div>
      </div>

      <div class="intel-meta-strip">
        <span><b>Location:</b> ${esc(locations)}</span>
        ${j.experience ? `<span><b>Experience:</b> ${esc(j.experience)}</span>` : ""}
        ${j.rate_or_salary ? `<span><b>Rate:</b> ${esc(j.rate_or_salary)}</span>` : ""}
      </div>

      <div class="skill-section">
        <small>REQUIRED SKILLS</small>
        <div class="skill-chips">
          ${
            visibleSkills.length
              ? visibleSkills.map((s) => `<span class="chip">${esc(s)}</span>`).join("") +
                (extraSkills ? `<span class="chip more">+${extraSkills} more</span>` : "")
              : `<span class="muted-inline">No explicit skills listed</span>`
          }
        </div>
      </div>

      <div class="intel-card-foot">
        <div class="contact-mini">
          <small>RECRUITER</small>
          <span>${esc(recruiterLabel)}</span>
        </div>
        <div class="card-actions">
          <span class="source-tag">Source: LinkedIn</span>
          ${
            j.post_url
              ? `<a href="${esc(j.post_url)}" target="_blank" rel="noopener" class="ext-link" data-stop-card="1">Original post ↗</a>`
              : ""
          }
        </div>
      </div>
    </article>
  `;
}

async function loadJobs() {
  try {
    const q = $("#jobSearch").value || "";
    const m = $("#jobMode").value || "all";
    const wm = $("#jobWorkMode").value || "all";
    const loc = $("#jobLocation").value || "";
    const sort = $("#jobSort").value || "newest";
    const data = await api(
      `/api/jobs?q=${encodeURIComponent(q)}&mode=${encodeURIComponent(m)}&work_mode=${encodeURIComponent(wm)}&location=${encodeURIComponent(loc)}&sort=${encodeURIComponent(sort)}`
    );
    jobsCache = data;
    $("#jobCount").textContent = `${data.length} record${data.length === 1 ? "" : "s"}`;
    $("#jobKpiTotal").textContent = data.length;
    $("#jobKpiContract").textContent = data.filter((j) =>
      toList(j.contract_type).some((x) => ["C2C", "W2", "C2H"].includes(x.toUpperCase()))
    ).length;
    $("#jobKpiRemote").textContent = data.filter((j) => String(j.work_mode || "").toUpperCase() === "REMOTE").length;
    $("#jobKpiContacts").textContent = data.reduce((sum, j) => sum + (j.recruiter_count || 0), 0);

    $("#jobsGrid").innerHTML = data.length
      ? data.map(renderJobCard).join("")
      : `<div class="panel empty">No job requirements match your filters.</div>`;

    $$("[data-job-card]").forEach((card) => {
      card.onclick = (e) => {
        if (e.target.closest("[data-stop-card]") || e.target.closest(".card-check")) return;
        showJob(card.dataset.jobCard);
      };
    });
    $$(".job-select").forEach((cb) => {
      cb.onchange = () => {
        const id = Number(cb.dataset.jobId);
        if (cb.checked) selectedJobIds.add(id);
        else selectedJobIds.delete(id);
        cb.closest(".intel-card").classList.toggle("selected", cb.checked);
        updateExportLabels();
      };
    });
    updateExportLabels();
  } catch (e) {
    toast(e.message);
  }
}

// ============================================================
// BUSINESS LEADS (COMPACT B2B CARDS + DETAIL MODAL)
// ============================================================

function renderLeadCard(l) {
  const rb = roleBadgeInfo(l.business_role, l.buyer_status);
  const products = toList(l.products);
  const locations = listText(l.location, l.country || "Unavailable");
  const emails = toList(l.contact_email);
  const contactText = l.primary_contact_name
    ? l.primary_contact_designation
      ? `${l.primary_contact_name} (${l.primary_contact_designation})`
      : l.primary_contact_name
    : "Unavailable";
  const checked = selectedLeadIds.has(l.id);
  const conf = String(l.confidence || "LOW").toUpperCase();
  const confCls = conf === "HIGH" ? "conf-high" : conf === "LOW" ? "conf-low" : "conf-med";
  const isSecondary = String(l.lead_tier || "").toUpperCase() === "SECONDARY_SUPPLIER";
  const tierLabel = isSecondary ? "Secondary Supplier" : "Primary Target";
  const sourceCount = Number(l.source_count || l.merged_post_count || 1);
  const confDetail = [
    l.industry_confidence ? `Ind: ${l.industry_confidence}` : null,
    l.classification_confidence ? `Role: ${l.classification_confidence}` : null,
  ].filter(Boolean).join(" · ");

  return `
    <article class="intel-card b2b-card ${checked ? "selected" : ""}" data-lead-card="${l.id}">
      <div class="intel-card-top">
        <div class="badge-group">
          <span class="role-pill ${rb.cls}">${esc(rb.label)}</span>
          <span class="pill ${isSecondary ? "slate-pill" : "teal-pill"}">${esc(tierLabel)}</span>
          ${l.lead_classification && l.lead_classification !== l.business_role ? `<span class="pill slate-pill">${esc(l.lead_classification)}</span>` : ""}
        </div>
        <div class="card-top-right">
          <span class="posted-date">${esc(l.date_text ? `Posted ${l.date_text.replace(/[•·]+$/g, "").trim()}` : "Date unavailable")}</span>
          <label class="card-check" title="Select for CSV export">
            <input type="checkbox" class="lead-select" data-lead-id="${l.id}" ${checked ? "checked" : ""}>
          </label>
        </div>
      </div>

      <div class="intel-card-head">
        <h3>${esc(l.business_name || "Business name unavailable")}</h3>
        <div class="intel-sub">${esc(l.business_category || l.business_type || "Category unavailable")}</div>
      </div>

      ${l.qualification_reason ? `<div class="qual-reason-bar">${esc(l.qualification_reason)}</div>` : ""}

      <div class="b2b-kv-table">
        <div><span>Business type</span><b>${esc(l.business_type || "Unavailable")}</b></div>
        <div><span>Classification</span><b>${esc(l.lead_classification || rb.shortLabel)}</b></div>
        <div><span>Products</span><b>${esc(products.length ? products.slice(0, 4).join(", ") : "Unavailable")}</b></div>
        <div><span>Location</span><b>${esc(locations)}</b></div>
        <div><span>Contact person</span><b>${esc(contactText)}</b></div>
        <div><span>Email</span><b>${
          emails.length
            ? `<a href="mailto:${esc(emails[0])}" data-stop-card="1">${esc(emails[0])}</a>`
            : "Unavailable"
        }</b></div>
      </div>

      <div class="intel-card-foot">
        <div class="contact-mini">
          <small>CONFIDENCE${confDetail ? ` (${esc(confDetail)})` : ""}</small>
          <span class="conf-badge ${confCls}">${esc(conf)}</span>
        </div>
        <div class="card-actions">
          <span class="source-tag">LinkedIn (${sourceCount} post${sourceCount === 1 ? "" : "s"})</span>
          ${
            l.post_url
              ? `<a href="${esc(l.post_url)}" target="_blank" rel="noopener" class="ext-link" data-stop-card="1">Original post ↗</a>`
              : `<button class="ext-link" type="button" data-open-evidence="${l.id}">View evidence</button>`
          }
        </div>
      </div>
    </article>
  `;
}

async function loadLeads() {
  try {
    const q = $("#leadSearch").value || "";
    const role = $("#leadRole").value || "all";
    const buyerStatus = $("#leadBuyerStatus") ? $("#leadBuyerStatus").value || "all" : "all";
    const tier = $("#leadTier") ? $("#leadTier").value || "all" : "all";
    const conf = $("#leadConfidence").value || "all";
    const loc = $("#leadLocation").value || "";
    const cat = $("#leadCategory").value || "";
    const sort = $("#leadSort").value || "newest";
    const cls = currentLeadView || "ALL";
    const res = await api(
      `/api/leads?q=${encodeURIComponent(q)}&role=${encodeURIComponent(role)}&classification=${encodeURIComponent(cls)}&buyer_status=${encodeURIComponent(buyerStatus)}&tier=${encodeURIComponent(tier)}&confidence=${encodeURIComponent(conf)}&location=${encodeURIComponent(loc)}&category=${encodeURIComponent(cat)}&sort=${encodeURIComponent(sort)}`
    );
    const items = res.items || [];
    const counts = res.counts || {};
    leadsCache = items;

    $("#leadCountPosts").textContent = counts.posts_collected ?? 0;
    $("#leadCountTotal").textContent = counts.relevant_leads ?? items.length;
    $("#leadCountBuyers").textContent = counts.buyers ?? 0;
    $("#leadCountSellers").textContent = counts.sellers ?? 0;
    $("#leadResultCount").textContent = `${items.length} lead${items.length === 1 ? "" : "s"}`;

    $("#leadsGrid").innerHTML = items.length
      ? items.map(renderLeadCard).join("")
      : `<div class="panel empty">No business leads match your filters yet.</div>`;

    $$("[data-lead-card]").forEach((card) => {
      card.onclick = (e) => {
        if (e.target.closest("[data-stop-card]") || e.target.closest(".card-check")) return;
        showLead(card.dataset.leadCard);
      };
    });
    $$("[data-open-evidence]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        showLead(btn.dataset.openEvidence);
      };
    });
    $$(".lead-select").forEach((cb) => {
      cb.onchange = () => {
        const id = Number(cb.dataset.leadId);
        if (cb.checked) selectedLeadIds.add(id);
        else selectedLeadIds.delete(id);
        cb.closest(".intel-card").classList.toggle("selected", cb.checked);
        updateExportLabels();
      };
    });
    updateExportLabels();
  } catch (e) {
    toast(e.message);
  }
}

function updateExportLabels() {
  const jobSel = [...selectedJobIds].filter((id) => jobsCache.some((j) => j.id === id)).length;
  const leadSel = [...selectedLeadIds].filter((id) => leadsCache.some((l) => l.id === id)).length;
  $("#exportJobs").textContent = jobSel ? `↓ Export selected (${jobSel})` : "↓ Export CSV";
  $("#exportLeads").textContent = leadSel ? `↓ Export selected (${leadSel})` : "↓ Export CSV";
}

function downloadCsv(rows, filename) {
  if (!rows.length) {
    toast("No records available to export.");
    return;
  }
  const keys = Object.keys(rows[0]);
  const csv = [
    keys.join(","),
    ...rows.map((r) =>
      keys
        .map((k) => {
          const val = Array.isArray(r[k]) ? r[k].join("; ") : typeof r[k] === "object" && r[k] ? JSON.stringify(r[k]) : r[k] ?? "";
          return '"' + String(val).replace(/"/g, '""') + '"';
        })
        .join(",")
    ),
  ].join("\r\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8;" }));
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

// ============================================================
// DIRECTORIES & SOURCE LIBRARY
// ============================================================

async function loadRecruiters() {
  try {
    const d = await api(`/api/recruiters?q=${encodeURIComponent($("#recruiterSearch").value || "")}`);
    $("#recruiterCount").textContent = `${d.length} contacts`;
    renderTable(
      "#recruitersTable",
      d,
      (r) => {
        const emails = toList(r.recruiter_email);
        const phones = toList(r.recruiter_phone);
        return `
          <td><span class="cell-title">${esc(r.recruiter_name || "Name unavailable")}</span><span class="cell-sub">Recruiter #${r.id}</span></td>
          <td>${esc(r.recruiter_company || "—")}</td>
          <td>${emails.length ? emails.map((e) => `<a href="mailto:${esc(e)}">${esc(e)}</a>`).join("<br>") : "—"}</td>
          <td>${esc(phones.length ? phones.join(", ") : "—")}</td>
          <td>${r.recruiter_profile ? `<a href="${esc(r.recruiter_profile)}" target="_blank" rel="noopener">Open profile ↗</a>` : "—"}</td>`;
      },
      "No recruiter contacts found.",
      5
    );
  } catch (e) {
    toast(e.message);
  }
}

async function loadContacts() {
  try {
    const d = await api(`/api/contacts?q=${encodeURIComponent($("#contactSearch").value || "")}`);
    $("#contactCount").textContent = `${d.length} contacts`;
    renderTable(
      "#contactsTable",
      d,
      (c) => {
        const emails = toList(c.contact_email);
        const phones = toList(c.contact_phone);
        const rb = roleBadgeInfo(c.business_role);
        return `
          <td><span class="cell-title">${esc(c.contact_name || "Name unavailable")}</span><span class="cell-sub">${esc(c.designation || "Decision maker")}</span></td>
          <td>${esc(c.business_name || "—")} ${c.business_role ? `<span class="role-pill ${rb.cls}" style="margin-left:6px">${esc(rb.shortLabel)}</span>` : ""}</td>
          <td>${emails.length ? emails.map((e) => `<a href="mailto:${esc(e)}">${esc(e)}</a>`).join("<br>") : "—"}</td>
          <td>${esc(phones.length ? phones.join(", ") : "—")}</td>
          <td>${
            c.contact_linkedin_profile
              ? `<a href="${esc(c.contact_linkedin_profile)}" target="_blank" rel="noopener">LinkedIn ↗</a>`
              : c.business_lead_id
              ? `<button class="text-link" data-open-lead="${c.business_lead_id}">View lead ↗</button>`
              : "—"
          }</td>`;
      },
      "No B2B business contacts found yet.",
      5
    );
    $$("[data-open-lead]").forEach((b) => (b.onclick = () => showLead(b.dataset.openLead)));
  } catch (e) {
    toast(e.message);
  }
}

async function loadCandidates() {
  try {
    const d = await api(`/api/candidates?q=${encodeURIComponent($("#candidateSearch").value || "")}`);
    $("#candidateCount").textContent = `${d.length} records`;
    renderTable(
      "#candidatesTable",
      d,
      (r) => `
        <td><span class="cell-title">${esc(r.candidate_name || "Name unavailable")}</span><span class="cell-sub">Candidate #${r.id}</span></td>
        <td>${esc(listText(r.candidate_email))}</td>
        <td>${esc(listText(r.skills))}</td>
        <td>${esc(r.experience || "—")}</td>
        <td>${esc(listText(r.location))}</td>
        <td>${r.post_url ? `<a href="${esc(r.post_url)}" target="_blank" rel="noopener">View ↗</a>` : "—"}</td>`,
      "No candidate marketing records found.",
      6
    );
  } catch (e) {
    toast(e.message);
  }
}

async function loadPosts() {
  try {
    const cat = $("#postCategory").value || "all";
    const mode = $("#postMode").value || "all";
    const q = $("#postSearch").value || "";
    const d = await api(
      `/api/posts?category=${encodeURIComponent(cat)}&search_mode=${encodeURIComponent(mode)}&q=${encodeURIComponent(q)}`
    );
    $("#postCount").textContent = `${d.length} sources`;
    $("#postList").innerHTML = d.length
      ? d
          .map(
            (p) => `
          <article class="post-card">
            <div class="post-card-head">
              <div>
                <b>${esc(p.linkedin_author || p.linkedin_group_name || "LinkedIn source")}</b>
                <div><small>${esc(p.post_category || "Unclassified")} ${p.search_mode ? `· ${esc(p.search_mode)}` : ""} · ${esc(p.date_text || "Date unknown")}</small></div>
              </div>
              ${p.post_url ? `<a href="${esc(p.post_url)}" target="_blank" rel="noopener">Open LinkedIn ↗</a>` : ""}
            </div>
            <p>${esc((p.original_content || "No original content available").slice(0, 800))}${(p.original_content || "").length > 800 ? "…" : ""}</p>
          </article>`
          )
          .join("")
      : `<div class="empty">No source posts found.</div>`;
  } catch (e) {
    toast(e.message);
  }
}

// ============================================================
// DETAIL MODALS (STRUCTURED INFO FIRST + ORIGINAL POST EVIDENCE)
// ============================================================

async function showJob(id) {
  try {
    const d = await api(`/api/jobs/${id}`);
    const j = d.job;
    const fields = [
      ["Job title", j.job_title],
      ["Related titles", listText(j.related_titles)],
      ["Company", j.company_name],
      ["Client", j.client_name],
      ["Vendor", j.vendor_name],
      ["Location", listText(j.location)],
      ["Country", j.country],
      ["Experience", j.experience],
      ["Employment arrangement", listText(j.employment_arrangement)],
      ["Contract type", listText(j.contract_type)],
      ["Work mode", formatWorkMode(j) || "—"],
      ["Work authorization", listText(j.work_authorization)],
      ["Salary / rate", j.rate_or_salary],
      ["Contract duration", j.contract_duration],
      ["Confidence", j.confidence],
      ["Duplicate check", j.duplicate_status || "—"],
      ["Required skills", listText(j.required_skills)],
      ["Summary", j.summary],
      ["Responsibilities", listText(j.job_responsibilities)],
      ["Eligibility requirements", listText(j.eligibility_requirements)],
    ];

    $("#modalEyebrow").textContent = "RECRUITMENT REQUIREMENT";
    $("#modalTitle").textContent = j.job_title || "Job requirement";
    $("#modalBody").innerHTML = `
      <div class="detail-grid">
        ${fields
          .map(
            ([k, v]) => `
            <div class="detail-item">
              <label>${esc(k)}</label>
              <div>${esc(v || "—")}</div>
            </div>`
          )
          .join("")}
      </div>

      <h3 class="detail-section">Recruiter contacts (${d.recruiters.length})</h3>
      ${
        d.recruiters.length
          ? d.recruiters
              .map((r) => {
                const emails = toList(r.recruiter_email);
                const phones = toList(r.recruiter_phone);
                return `
                  <div class="detail-item" style="margin-bottom:8px">
                    <b>${esc(r.recruiter_name || "Name unavailable")}</b>
                    <div>
                      ${emails.length ? emails.map((e) => `<a href="mailto:${esc(e)}">${esc(e)}</a>`).join(", ") : "No email"}
                      ${r.recruiter_company ? ` · ${esc(r.recruiter_company)}` : ""}
                      ${phones.length ? ` · ${esc(phones.join(", "))}` : ""}
                      ${r.recruiter_profile ? ` · <a href="${esc(r.recruiter_profile)}" target="_blank" rel="noopener">Profile ↗</a>` : ""}
                    </div>
                  </div>`;
              })
              .join("")
          : `<div class="empty">No linked recruiter contacts.</div>`
      }

      <h3 class="detail-section">Supporting source evidence (${d.sources.length})</h3>
      ${
        d.sources.length
          ? d.sources
              .map(
                (s) => `
                <div class="evidence-box">
                  <div class="evidence-head">
                    <span>${esc(s.date_text || "Date unknown")} · ${esc(s.linkedin_author || s.linkedin_group_name || "Unknown author")} ${s.search_query ? `· Query: "${esc(s.search_query)}"` : ""}</span>
                    ${s.post_url ? `<a href="${esc(s.post_url)}" target="_blank" rel="noopener">Open original post ↗</a>` : ""}
                  </div>
                  <p>${esc(s.original_content || "No original content recorded.")}</p>
                </div>`
              )
              .join("")
          : `<div class="empty">No source record linked.</div>`
      }
    `;
    $("#detailModal").classList.add("show");
  } catch (e) {
    toast(e.message);
  }
}

async function showLead(id) {
  try {
    const d = await api(`/api/leads/${id}`);
    const l = d.lead;
    const rb = roleBadgeInfo(l.business_role);
    const siteHref = sanitizeHref(l.website);
    const liHref = sanitizeHref(l.company_linkedin_url);

    const fields = [
      ["Business name", l.business_name || "Unavailable"],
      ["Business category", l.business_category || "Unavailable"],
      ["Business type", l.business_type || "Unavailable"],
      ["Lead classification", l.lead_classification || rb.shortLabel],
      ["Business role", rb.label],
      ["Buyer status", l.buyer_status || "Unavailable"],
      ["Lead tier", l.lead_tier === "SECONDARY_SUPPLIER" ? "Secondary Supplier" : "Primary Target"],
      ["Qualification status", l.qualification_status || "QUALIFIED"],
      ["Qualification reason", l.qualification_reason || "Unavailable"],
      ["Purchasing intent", l.purchasing_intent || "Unavailable"],
      ["Evidence quote", l.evidence_quote || "Unavailable"],
      ["Role classification rationale", l.buyer_or_seller_reason || "Unavailable"],
      ["Products / offerings", listText(l.products, "Unavailable")],
      ["Target market", listText(l.target_market, "Unavailable")],
      ["Location", listText(l.location, "Unavailable")],
      ["Country", l.country || "Unavailable"],
      ["Contact method", listText(l.contact_method, "Unavailable")],
      ["Overall confidence", l.confidence || "Unavailable"],
      ["Industry confidence", l.industry_confidence || "Unavailable"],
      ["Classification confidence", l.classification_confidence || "Unavailable"],
      ["Duplicate check", l.duplicate_status || "NO_DUPLICATE_FOUND"],
      ["Summary", l.summary || "Unavailable"],
    ];

    $("#modalEyebrow").textContent = "B2B BUSINESS LEAD";
    $("#modalTitle").textContent = l.business_name || l.business_category || "Business lead";
    $("#modalBody").innerHTML = `
      <div class="detail-grid">
        ${fields
          .map(
            ([k, v]) => `
            <div class="detail-item">
              <label>${esc(k)}</label>
              <div>${esc(v || "—")}</div>
            </div>`
          )
          .join("")}
        <div class="detail-item">
          <label>Website</label>
          <div>${siteHref ? `<a href="${esc(siteHref)}" target="_blank" rel="noopener">${esc(l.website)} ↗</a>` : esc(l.website || "—")}</div>
        </div>
        <div class="detail-item">
          <label>Company LinkedIn</label>
          <div>${liHref ? `<a href="${esc(liHref)}" target="_blank" rel="noopener">Open company page ↗</a>` : "—"}</div>
        </div>
      </div>

      <h3 class="detail-section">Decision-makers & contacts (${d.contacts.length})</h3>
      ${
        d.contacts.length
          ? d.contacts
              .map((c) => {
                const emails = toList(c.contact_email);
                const phones = toList(c.contact_phone);
                return `
                  <div class="detail-item" style="margin-bottom:8px">
                    <b>${esc(c.contact_name || "Contact person unavailable")}</b>${c.designation ? ` · <span>${esc(c.designation)}</span>` : ""}
                    <div>
                      ${emails.length ? emails.map((e) => `<a href="mailto:${esc(e)}">${esc(e)}</a>`).join(", ") : "No email"}
                      ${phones.length ? ` · ${esc(phones.join(", "))}` : ""}
                      ${c.contact_linkedin_profile ? ` · <a href="${esc(c.contact_linkedin_profile)}" target="_blank" rel="noopener">LinkedIn ↗</a>` : ""}
                    </div>
                  </div>`;
              })
              .join("")
          : `<div class="empty">No individual business contact extracted.</div>`
      }

      <h3 class="detail-section">Supporting source evidence (${d.sources.length})</h3>
      ${
        d.sources.length
          ? d.sources
              .map(
                (s) => `
                <div class="evidence-box">
                  <div class="evidence-head">
                    <span>${esc(s.date_text || "Date unknown")} · ${esc(s.linkedin_author || s.linkedin_group_name || "Unknown author")} ${s.search_query ? `· Query: "${esc(s.search_query)}"` : ""}</span>
                    ${s.post_url ? `<a href="${esc(s.post_url)}" target="_blank" rel="noopener">Open original post ↗</a>` : ""}
                  </div>
                  <p>${esc(s.original_content || "No original content recorded.")}</p>
                </div>`
              )
              .join("")
          : `<div class="empty">No source record linked.</div>`
      }
    `;
    $("#detailModal").classList.add("show");
  } catch (e) {
    toast(e.message);
  }
}

$("#modalClose").onclick = () => $("#detailModal").classList.remove("show");
$("#detailModal").onclick = (e) => {
  if (e.target.id === "detailModal") $("#detailModal").classList.remove("show");
};

// ============================================================
// PIPELINE STATUS & SEARCH EXECUTION
// ============================================================

function updatePipeline(s) {
  const running = s.running;
  const stage = s.stage || "Idle";
  const modeLabel = s.search_mode ? ` (${s.search_mode === "B2B_LEAD_GENERATION" ? "B2B" : "Recruitment"})` : "";

  $("#pipelineStage").textContent = (stage === "Idle" ? "Ready to discover" : stage) + (running || stage === "Completed" ? modeLabel : "");
  $("#pipelineMessage").textContent = s.message || "No active workflow.";
  $("#pipelineState").textContent = running ? "RUNNING" : stage.toUpperCase();
  $("#pipelineDot").style.background = running ? "#e5a33c" : "#39b78f";

  $("#activityStage").textContent = stage + modeLabel;
  $("#activityMessage").textContent = s.message || "No active search.";
  $("#activityDot").style.background = running ? "#e5a33c" : "#39b78f";

  const progress = running
    ? ({
        "Understanding request": 10,
        "Request analyzed": 20,
        "LinkedIn collection": 42,
        "AI analysis": 68,
        Filtering: 82,
        "Database import": 93,
      }[stage] || 45)
    : stage === "Completed"
    ? 100
    : 0;

  $("#progressBar").style.width = progress + "%";
  $("#activityProgress").style.width = progress + "%";
  $("#topStatus").textContent = running ? "Workflow running" : "System ready";

  $("#logList").innerHTML =
    (s.logs || [])
      .slice()
      .reverse()
      .map(
        (l) =>
          `<div class="log-item"><span class="log-time">${esc(l.time)}</span><span class="log-text">${esc(l.message)}</span></div>`
      )
      .join("") || "<div class='empty'>No activity recorded yet.</div>";

  const openBtn = $("#openCompletedResults");
  if (openBtn) {
    if (!running && stage === "Completed" && s.last_result) {
      const target = s.last_result.search_mode === "B2B_LEAD_GENERATION" ? "leads" : "jobs";
      openBtn.style.display = "inline-flex";
      openBtn.textContent = target === "leads" ? "View Business Leads →" : "View Job Requirements →";
      openBtn.onclick = () => {
        const origQuery = s.last_result.original_query || "";
        if (target === "leads") {
          if ($("#leadSearch")) $("#leadSearch").value = origQuery;
          if ($("#leadLocation")) $("#leadLocation").value = "";
        } else {
          if ($("#jobSearch")) $("#jobSearch").value = origQuery;
          if ($("#jobLocation")) $("#jobLocation").value = "";
        }
        nav(target);
      };
    } else {
      openBtn.style.display = "none";
    }
  }
}

async function loadStatus() {
  try {
    const s = await api("/api/pipeline/status");
    updatePipeline(s);
    if (s.error) toast(s.error);
    if (!s.running && poller) {
      clearInterval(poller);
      poller = null;
      loadDashboard();
    }
  } catch {}
}

$("#runSearch").onclick = async () => {
  const query = $("#searchQuery").value.trim();
  if (!query) {
    toast("Describe what you want to discover first.");
    $("#searchQuery").focus();
    return;
  }
  const b = $("#runSearch");
  b.disabled = true;
  b.innerHTML = "Starting workflow…";
  try {
    await api("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query,
        run_linkedin: $("#runLinkedin").checked,
        mode_hint: currentMode,
      }),
    });
    toast("Discovery workflow started");
    nav("activity");
    loadStatus();
    if (poller) clearInterval(poller);
    poller = setInterval(loadStatus, 2500);
  } catch (e) {
    toast(e.message);
  } finally {
    b.disabled = false;
    b.innerHTML = "Generate strategy & start discovery <span>→</span>";
  }
};

$$(".mode-card").forEach(
  (b) =>
    (b.onclick = () => {
      $$(".mode-card").forEach((x) => x.classList.remove("selected"));
      b.classList.add("selected");
      currentMode = b.dataset.mode;
      $("#searchQuery").placeholder =
        currentMode === "b2b"
          ? "Example: Find home decor retailers, wholesalers and purchasing decision makers in the United States…"
          : "Example: Find Java backend developers for C2C contract opportunities in the United States…";
    })
);

$$(".example").forEach(
  (b) =>
    (b.onclick = () => {
      $("#searchQuery").value = b.dataset.example;
      currentMode = b.dataset.example.toLowerCase().includes("retailer") || b.dataset.example.toLowerCase().includes("decor") ? "b2b" : "recruitment";
      $$(".mode-card").forEach((x) => x.classList.toggle("selected", x.dataset.mode === currentMode));
    })
);

// Filters & search listeners
["jobSearch", "jobLocation"].forEach((id) => $("#" + id).addEventListener("input", loadJobs));
["jobMode", "jobWorkMode", "jobSort"].forEach((id) => $("#" + id).addEventListener("change", loadJobs));

["leadSearch", "leadLocation", "leadCategory"].forEach((id) => $("#" + id).addEventListener("input", loadLeads));
["leadRole", "leadBuyerStatus", "leadTier", "leadConfidence", "leadSort"].forEach((id) => {
  const el = $("#" + id);
  if (el) el.addEventListener("change", loadLeads);
});

$("#recruiterSearch").addEventListener("input", loadRecruiters);
$("#contactSearch").addEventListener("input", loadContacts);
$("#candidateSearch").addEventListener("input", loadCandidates);
$("#postSearch").addEventListener("input", loadPosts);
$("#postCategory").addEventListener("change", loadPosts);
$("#postMode").addEventListener("change", loadPosts);
$("#refreshActivity").onclick = loadStatus;

$("#selectAllJobs").onchange = (e) => {
  if (e.target.checked) jobsCache.forEach((j) => selectedJobIds.add(j.id));
  else jobsCache.forEach((j) => selectedJobIds.delete(j.id));
  loadJobs();
};

$("#selectAllLeads").onchange = (e) => {
  if (e.target.checked) leadsCache.forEach((l) => selectedLeadIds.add(l.id));
  else leadsCache.forEach((l) => selectedLeadIds.delete(l.id));
  loadLeads();
};

$("#exportJobs").onclick = () => {
  const selected = jobsCache.filter((j) => selectedJobIds.has(j.id));
  const rows = selected.length ? selected : jobsCache;
  downloadCsv(rows, "job_requirements.csv");
};

$("#exportLeads").onclick = () => {
  const selected = leadsCache.filter((l) => selectedLeadIds.has(l.id));
  const rows = selected.length ? selected : leadsCache;
  downloadCsv(rows, "business_leads.csv");
};

let currentUser = null;

function getCookie(name) {
  const match = document.cookie
    .split("; ")
    .find((row) => row.startsWith(name + "="));
  return match ? decodeURIComponent(match.split("=").slice(1).join("=")) : "";
}

function userInitials(fullName) {
  const parts = String(fullName || "RI").trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "RI";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function applyUserToChrome(user) {
  currentUser = user;
  const initials = userInitials(user.full_name);
  const avatar = $("#sidebarAvatar");
  const topAvatar = $("#topAvatarBtn");
  const nameEl = $("#sidebarUserName");
  const subEl = $("#sidebarUserSub");
  if (avatar) avatar.textContent = initials;
  if (topAvatar) topAvatar.textContent = initials;
  if (nameEl) nameEl.textContent = user.full_name || "RecruitIQ User";
  if (subEl) subEl.textContent = user.designation || user.email || "Active";
}

async function authFetch(url, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = new Headers(options.headers || {});
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    const csrf = getCookie("recruitiq_csrf");
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }
  const res = await fetch(url, { ...options, credentials: "same-origin", headers });
  if (res.status === 401) {
    window.location.replace("/login");
    throw new Error("Session expired");
  }
  return res;
}

async function openProfileModal() {
  if (!currentUser) return;
  const res = await authFetch("/api/auth/me");
  const user = await res.json();
  applyUserToChrome(user);

  const sessRes = await authFetch("/api/auth/sessions");
  const sessData = sessRes.ok ? await sessRes.json() : { sessions: [] };

  $("#modalEyebrow").textContent = "ACCOUNT & PROFILE";
  $("#modalTitle").textContent = user.full_name || "My Account";
  $("#modalBody").innerHTML = `
    <form id="profileForm">
      <div class="profile-form-grid">
        <label>Full Name<input type="text" id="profName" value="${esc(user.full_name || "")}" required></label>
        <label>Email (read-only)<input type="email" value="${esc(user.email || "")}" disabled></label>
        <label>Phone<input type="text" id="profPhone" value="${esc(user.phone || "")}"></label>
        <label>Company<input type="text" id="profCompany" value="${esc(user.company_name || "")}"></label>
        <label>Designation<input type="text" id="profDesignation" value="${esc(user.designation || "")}"></label>
        <label>Location<input type="text" id="profLocation" value="${esc(user.location || "")}"></label>
        <label>Company Website<input type="text" id="profWebsite" value="${esc(user.website || "")}" placeholder="https://company.com"></label>
        <label>Preferred Tone<input type="text" id="profTone" value="${esc(user.preferred_tone || "professional")}"></label>
        <label style="grid-column:1/-1">Products / Services<input type="text" id="profProducts" value="${esc(user.products_services || "")}" placeholder="e.g. Handcrafted home decor, Java staffing"></label>
        <label style="grid-column:1/-1">Email Signature<input type="text" id="profSignature" value="${esc(user.email_signature || "")}" placeholder="Best regards, Name | Company"></label>
      </div>
      <div class="profile-actions">
        <button type="submit" class="primary-btn">Save Profile</button>
        <button type="button" class="secondary-btn" id="logoutBtn">Log out</button>
        <button type="button" class="btn-danger" id="logoutAllBtn">Log out all devices</button>
      </div>
    </form>

    <div class="profile-modal-section">
      <h4>Change Password</h4>
      <form id="changePwForm">
        <div class="profile-form-grid">
          <label>Current Password<input type="password" id="curPw" required></label>
          <label>New Password (min 12 chars)<input type="password" id="newPw" required></label>
          <label>Confirm New Password<input type="password" id="confPw" required></label>
        </div>
        <button type="submit" class="secondary-btn">Update Password</button>
      </form>
    </div>

    <div class="profile-modal-section">
      <h4>Active Sessions (${(sessData.sessions || []).length})</h4>
      <div class="session-list">
        ${(sessData.sessions || []).map((s) => `
          <div class="session-item">
            <div>
              <b>${s.is_current ? "Current session" : "Device session"}</b>
              <div>${esc(s.ip_address || "unknown IP")} · Last active: ${esc(s.last_activity_at)}</div>
            </div>
            ${s.is_current ? "" : `<button type="button" class="secondary-btn revoke-sess-btn" data-id="${s.session_id}">Revoke</button>`}
          </div>
        `).join("") || "<div class='empty'>No active sessions.</div>"}
      </div>
    </div>
  `;
  $("#detailModal").classList.add("show");

  $("#profileForm").onsubmit = async (e) => {
    e.preventDefault();
    const r = await authFetch("/api/auth/profile", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        full_name: $("#profName").value.trim(),
        phone: $("#profPhone").value.trim() || null,
        company_name: $("#profCompany").value.trim() || null,
        designation: $("#profDesignation").value.trim() || null,
        location: $("#profLocation").value.trim() || null,
        website: $("#profWebsite").value.trim() || null,
        preferred_tone: $("#profTone").value.trim() || "professional",
        products_services: $("#profProducts").value.trim() || null,
        email_signature: $("#profSignature").value.trim() || null,
      }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) return toast(d.detail || "Could not update profile.");
    applyUserToChrome(d.user);
    toast("Profile updated.");
  };

  $("#changePwForm").onsubmit = async (e) => {
    e.preventDefault();
    const r = await authFetch("/api/auth/change-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        current_password: $("#curPw").value,
        new_password: $("#newPw").value,
        confirm_password: $("#confPw").value,
      }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) return toast(d.detail || "Could not update password.");
    $("#changePwForm").reset();
    toast("Password updated.");
  };

  $("#logoutBtn").onclick = async () => {
    await authFetch("/api/auth/logout", { method: "POST" });
    window.location.replace("/login");
  };

  $("#logoutAllBtn").onclick = async () => {
    await authFetch("/api/auth/logout-all", { method: "POST" });
    window.location.replace("/login");
  };

  $$(".revoke-sess-btn").forEach((btn) => {
    btn.onclick = async () => {
      const r = await authFetch(`/api/auth/sessions/${btn.dataset.id}`, { method: "DELETE" });
      if (r.ok) {
        toast("Session revoked.");
        openProfileModal();
      }
    };
  });
}

$("#sidebarProfileBtn")?.addEventListener("click", openProfileModal);
$("#topAvatarBtn")?.addEventListener("click", openProfileModal);
$("#topLogoutBtn")?.addEventListener("click", async () => {
  try {
    await authFetch("/api/auth/logout", { method: "POST" });
  } catch {}
  window.location.replace("/login");
});

async function loadSearchHistory() {
  const body = $("#searchHistoryBody");
  if (!body) return;
  try {
    const data = await api("/api/search-history");
    const items = data.items || [];
    body.innerHTML = items.length
      ? items
          .map(
            (s) => `<tr>
              <td><b>${esc(s.search_query)}</b></td>
              <td><span class="badge">${esc(s.search_mode)}</span></td>
              <td>${esc(s.result_count)}</td>
              <td>${esc(s.created_at)}</td>
            </tr>`
          )
          .join("")
      : '<tr><td colspan="4" class="empty">No search history recorded yet.</td></tr>';
  } catch (e) {
    body.innerHTML = `<tr><td colspan="4" class="empty">${esc(e.message)}</td></tr>`;
  }
}

function activityStatusLabel(status) {
  const s = String(status || "").toUpperCase();
  if (s === "SENT") return "✓ Completed · Sent";
  if (s === "REPLIED") return "✓ Completed · Replied";
  if (s === "APPROVED") return "Approved · Ready";
  if (s === "DRAFTED") return "Draft Created";
  if (s === "SELECTED") return "Selected";
  if (s === "FOLLOWUP") return "Follow-up Pending";
  if (s === "DISMISSED") return "Dismissed";
  return s || "—";
}

function activityActionButton(item, type) {
  const s = String(item.status || "").toUpperCase();
  if (s === "SENT" || s === "REPLIED") {
    return `<button class="secondary-btn view-email-center-btn">View Sent</button>`;
  }
  if (s === "DRAFTED" || s === "APPROVED") {
    return `<button class="secondary-btn view-email-center-btn">${s === "APPROVED" ? "Send in Email Center" : "Open Draft"}</button>`;
  }
  if (s === "DISMISSED") {
    return `<span style="color:var(--muted);font-size:12px">Dismissed</span>`;
  }
  return `<button class="secondary-btn gen-one-draft" data-type="${type}" data-id="${item.activity_id}">Draft Email</button>`;
}

let draftContinueTimer = null;
let draftHideTimer = null;
let notificationsCache = null;

function setDraftingStatus(state, message) {
  const targets = [
    $("#myActivityDraftStatus"),
    $("#emailCenterDraftStatus"),
    $("#draftFloatingPill"),
  ].filter(Boolean);

  clearTimeout(draftHideTimer);
  if (state === "idle") {
    targets.forEach((el) => {
      el.hidden = true;
      el.classList.remove("started", "continuing", "completed", "error");
    });
    return;
  }

  targets.forEach((el) => {
    el.hidden = false;
    el.classList.remove("started", "continuing", "completed", "error");
    el.classList.add(state);
    const textEl = el.querySelector(".draft-status-text");
    if (textEl) textEl.textContent = message;
  });

  if (state === "completed" || state === "error") {
    draftHideTimer = setTimeout(() => {
      const pill = $("#draftFloatingPill");
      if (pill) pill.hidden = true;
    }, 8000);
  }
}

function beginDraftingIndicator(label = "") {
  clearTimeout(draftContinueTimer);
  setDraftingStatus("started", label ? `Drafting started (${label})…` : "Drafting started…");
  draftContinueTimer = setTimeout(() => {
    setDraftingStatus("continuing", label ? `Drafting is continuing (${label})…` : "Drafting is continuing…");
  }, 650);
}

function finishDraftingIndicator(ok, message) {
  clearTimeout(draftContinueTimer);
  draftContinueTimer = null;
  setDraftingStatus(ok ? "completed" : "error", message);
}

function formatFileSize(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const raw = String(reader.result || "");
      const idx = raw.indexOf(",");
      resolve(idx >= 0 ? raw.slice(idx + 1) : raw);
    };
    reader.onerror = () => reject(new Error(`Could not read ${file.name}`));
    reader.readAsDataURL(file);
  });
}

async function loadNotifications() {
  const badge = $("#notifBadge");
  const sub = $("#notifSub");
  const list = $("#notifList");
  const markAllBtn = $("#markAllReadBtn");
  if (!list) return;

  try {
    const data = await api("/api/email/notifications");
    notificationsCache = data;
    const replied = data.replied || [];
    const noResponse = data.no_response || [];
    const unread = Number(data.unread_count || 0);

    if (badge) {
      if (unread > 0) {
        badge.hidden = false;
        badge.textContent = unread > 99 ? "99+" : String(unread);
      } else {
        badge.hidden = true;
      }
    }

    if (markAllBtn) {
      markAllBtn.hidden = unread === 0;
    }

    if (data.mode === "REPLIES" && replied.length) {
      if (sub) sub.textContent = `${replied.length} repl${replied.length === 1 ? "y" : "ies"} received${unread ? ` · ${unread} unread` : ""}`;
      list.innerHTML = replied
        .map(
          (item) => `
          <div class="notif-item replied ${item.is_read ? "" : "unread"}" data-reply-id="${item.reply_id}">
            <div class="notif-item-top">
              <b>${esc(item.recipient_name)}</b>
              <span class="badge">${esc(item.reply_category || "REPLIED")}</span>
            </div>
            <div class="notif-item-meta">${esc(item.recipient_email)} · ${esc(item.subject || "(No subject)")}</div>
            <div class="notif-item-snippet">${esc(item.reply_snippet || "Reply received.")}</div>
            <div class="notif-item-meta">${esc(item.received_at || "")}</div>
          </div>`
        )
        .join("");

      $$("[data-reply-id]").forEach((el) => {
        el.onclick = async () => {
          const rid = Number(el.dataset.replyId);
          const item = replied.find((x) => Number(x.reply_id) === rid);
          if (item && !item.is_read) {
            try {
              await api(`/api/email/notifications/${rid}/read`, { method: "POST" });
            } catch {}
          }
          const panel = $("#notifPanel");
          const btn = $("#notifBtn");
          if (panel) panel.hidden = true;
          if (btn) btn.setAttribute("aria-expanded", "false");
          if (item) openReplyNotificationModal(item);
          loadNotifications();
        };
      });
    } else if (noResponse.length) {
      if (sub) sub.textContent = `${noResponse.length} sent · No replies yet`;
      list.innerHTML = noResponse
        .map(
          (item) => `
          <div class="notif-item">
            <div class="notif-item-top">
              <b>${esc(item.recipient_name)}</b>
            </div>
            <div class="notif-no-response">No response</div>
            <div class="notif-item-meta">${esc(item.recipient_email)} · ${esc(item.subject || "(No subject)")}</div>
          </div>`
        )
        .join("");
    } else {
      if (sub) sub.textContent = "No emails sent yet";
      list.innerHTML = '<div class="empty">No emails sent yet. Send an email to track replies here.</div>';
    }
  } catch (e) {
    if (sub) sub.textContent = "Unable to load notifications";
    list.innerHTML = `<div class="empty">${esc(e.message || "Failed to load notifications.")}</div>`;
  }
}

function openReplyNotificationModal(item) {
  $("#modalEyebrow").textContent = `REPLY RECEIVED · ${item.reply_category || "REPLIED"}`;
  $("#modalTitle").textContent = item.subject || "Email Reply";
  $("#modalBody").innerHTML = `
    <div class="detail-grid">
      <div class="detail-item"><label>From</label><div>${esc(item.recipient_name)}</div></div>
      <div class="detail-item"><label>Email</label><div>${esc(item.recipient_email)}</div></div>
      <div class="detail-item"><label>Received At</label><div>${esc(item.received_at || "—")}</div></div>
      <div class="detail-item"><label>Classification</label><div><span class="badge">${esc(item.reply_category || "REPLIED")}</span></div></div>
    </div>
    <h3 class="detail-section">Replied Email</h3>
    <div class="evidence-box">
      <p>${esc(item.reply_snippet || "No preview text available.")}</p>
    </div>
    <div class="profile-actions" style="margin-top:12px">
      <button type="button" class="primary-btn" id="openEmailCenterFromNotif">Open Email Center</button>
    </div>
  `;
  $("#detailModal").classList.add("show");
  $("#openEmailCenterFromNotif")?.addEventListener("click", () => {
    $("#detailModal").classList.remove("show");
    nav("email-center");
  });
}

async function syncGmailRepliesNow() {
  const btn1 = $("#syncRepliesBtn");
  const btn2 = $("#syncRepliesEmailCenterBtn");
  if (btn1) btn1.disabled = true;
  if (btn2) {
    btn2.disabled = true;
    btn2.textContent = "Checking…";
  }
  try {
    const res = await api("/api/email/notifications/sync", { method: "POST" });
    const added = Number(res.new_replies || 0);
    const errs = res.errors || [];
    if (added > 0) {
      toast(`✓ ${added} new repl${added === 1 ? "y" : "ies"} found!` + (errs.length ? ` (${errs.length} thread error${errs.length === 1 ? "" : "s"})` : ""));
    } else if (errs.length) {
      toast(`Could not sync ${errs.length} Gmail thread(s): ${errs[0]}`);
    } else {
      toast(`Checked ${res.checked_threads || 0} thread(s) · No new replies.`);
    }
    await loadNotifications();
    if ($("#page-email-center")?.classList.contains("active")) {
      await loadEmailCenter();
    }
  } catch (e) {
    toast(e.message || "Could not check Gmail replies.");
  } finally {
    if (btn1) btn1.disabled = false;
    if (btn2) {
      btn2.disabled = false;
      btn2.textContent = "↻ Check Replies";
    }
  }
}

$("#notifBtn")?.addEventListener("click", (e) => {
  e.stopPropagation();
  const panel = $("#notifPanel");
  const btn = $("#notifBtn");
  if (!panel || !btn) return;
  const nextHidden = !panel.hidden;
  panel.hidden = nextHidden;
  btn.setAttribute("aria-expanded", String(!nextHidden));
  if (!nextHidden) loadNotifications();
});

$("#notifPanel")?.addEventListener("click", (e) => e.stopPropagation());

document.addEventListener("click", () => {
  const panel = $("#notifPanel");
  const btn = $("#notifBtn");
  if (panel && !panel.hidden) {
    panel.hidden = true;
    if (btn) btn.setAttribute("aria-expanded", "false");
  }
});

$("#syncRepliesBtn")?.addEventListener("click", syncGmailRepliesNow);
$("#syncRepliesEmailCenterBtn")?.addEventListener("click", syncGmailRepliesNow);
$("#markAllReadBtn")?.addEventListener("click", async () => {
  try {
    await api("/api/email/notifications/read-all", { method: "POST" });
    await loadNotifications();
  } catch (e) {
    toast(e.message || "Could not mark notifications read.");
  }
});

async function loadMyActivity() {
  const jobBody = $("#myJobActivityBody");
  const leadBody = $("#myLeadActivityBody");
  if (!jobBody || !leadBody) return;
  const status = $("#myActivityStatus")?.value || "ALL";
  let data;
  try {
    data = await api(`/api/activity?status=${encodeURIComponent(status)}`);
  } catch (e) {
    toast(e.message || "Could not load activity.");
    jobBody.innerHTML = `<tr><td colspan="6" class="empty">${esc(e.message || "Failed to load activity.")}</td></tr>`;
    leadBody.innerHTML = `<tr><td colspan="6" class="empty">${esc(e.message || "Failed to load activity.")}</td></tr>`;
    return;
  }
  const jobs = data.jobs || [];
  const leads = data.leads || [];
  const sum = data.summary || {};

  if ($("#actSelectedCount")) $("#actSelectedCount").textContent = sum.selected ?? 0;
  if ($("#actDraftedCount")) $("#actDraftedCount").textContent = sum.drafted ?? 0;
  if ($("#actApprovedCount")) $("#actApprovedCount").textContent = sum.approved ?? 0;
  if ($("#actSentCount")) $("#actSentCount").textContent = sum.sent ?? 0;
  if ($("#actRepliedCount")) $("#actRepliedCount").textContent = sum.replied ?? 0;

  jobBody.innerHTML = jobs.length
    ? jobs
        .map(
          (j) => `<tr>
            <td><b>${esc(j.job_title)}</b></td>
            <td>${esc(j.company_name)}</td>
            <td>${esc(listText(j.location))}</td>
            <td><span class="badge">${esc(activityStatusLabel(j.status))}</span></td>
            <td>${esc(j.updated_at)}</td>
            <td>${activityActionButton(j, "JOB")}</td>
          </tr>`
        )
        .join("")
    : '<tr><td colspan="6" class="empty">No job activity yet.</td></tr>';

  leadBody.innerHTML = leads.length
    ? leads
        .map(
          (l) => `<tr>
            <td><b>${esc(l.business_name)}</b></td>
            <td>${esc(l.business_role || l.lead_classification)}</td>
            <td>${esc(listText(l.location))}</td>
            <td><span class="badge">${esc(activityStatusLabel(l.status))}</span></td>
            <td>${esc(l.updated_at)}</td>
            <td>${activityActionButton(l, "LEAD")}</td>
          </tr>`
        )
        .join("")
    : '<tr><td colspan="6" class="empty">No B2B lead activity yet.</td></tr>';

  $$(".view-email-center-btn").forEach((btn) => {
    btn.onclick = () => nav("email-center");
  });

  $$(".gen-one-draft").forEach((btn) => {
    btn.onclick = async () => {
      const origText = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Drafting…";
      beginDraftingIndicator("1 email");
      try {
        const type = btn.dataset.type;
        const id = Number(btn.dataset.id);
        const emailType = type === "JOB" ? "RECRUITER_OUTREACH" : "B2B_BUYER_OUTREACH";
        const res = await api("/api/email/drafts/generate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ activity_type: type, activity_ids: [id], email_type: emailType }),
        });
        if ((res.missing_email || []).length) {
          finishDraftingIndicator(false, "Drafting skipped: contact email is missing.");
          toast("Contact email is missing for this record (MISSING_EMAIL).");
        } else {
          const count = (res.drafts || []).length;
          finishDraftingIndicator(true, `Drafting completed (${count} draft ready)`);
          toast(`✓ Drafting completed! (${count} generated)`);
          loadDashboard();
          nav("email-center");
        }
      } catch (e) {
        finishDraftingIndicator(false, `Drafting failed: ${e.message || "Error generating draft"}`);
        toast(e.message || "Could not generate email draft.");
      } finally {
        btn.disabled = false;
        btn.textContent = origText;
      }
    };
  });
}

async function loadEmailCenter() {
  const accList = $("#gmailAccountsList");
  const draftsBody = $("#emailDraftsBody");
  const sentBody = $("#sentEmailsBody");
  if (!accList || !draftsBody || !sentBody) return;

  let accData, draftData, sentData;
  try {
    [accData, draftData, sentData] = await Promise.all([
      api("/api/email/accounts"),
      api("/api/email/drafts"),
      api("/api/email/sent"),
    ]);
  } catch (e) {
    toast(e.message || "Could not load Email Center.");
    draftsBody.innerHTML = `<tr><td colspan="5" class="empty">${esc(e.message || "Failed to load drafts.")}</td></tr>`;
    sentBody.innerHTML = `<tr><td colspan="5" class="empty">${esc(e.message || "Failed to load sent emails.")}</td></tr>`;
    return;
  }

  const accounts = (accData.items || []).filter((a) => a.connection_status === "CONNECTED");
  accList.innerHTML = accounts.length
    ? accounts
        .map(
          (a) => `<div class="session-item">
            <div><b>${esc(a.email_address)}</b> · <span class="badge">${esc(a.connection_status)}</span></div>
            <button class="secondary-btn disconnect-acc-btn" data-id="${a.account_id}">Disconnect</button>
          </div>`
        )
        .join("")
    : '<div class="empty">No Gmail accounts connected yet.</div>';

  const drafts = draftData.items || [];
  draftsBody.innerHTML = drafts.length
    ? drafts
        .map((d) => {
          const statusLabel =
            d.status === "SENT"
              ? "✓ Completed · SENT"
              : d.draft_stage === "REJECTED"
              ? "REJECTED"
              : d.status;
          const recipientDisplay = d.recipient_name
            ? `<b>${esc(d.recipient_name)}</b><br><small>${esc(d.recipient_email || "MISSING_EMAIL")}</small>`
            : esc(d.recipient_email || "MISSING_EMAIL");
          return `<tr>
            <td>${recipientDisplay}</td>
            <td><b>${esc(d.subject)}</b></td>
            <td>${esc(d.email_type || d.activity_type)}</td>
            <td><span class="badge">${esc(statusLabel)}</span></td>
            <td>
              <button class="secondary-btn edit-draft-btn" data-id="${d.draft_id}">${d.status === "SENT" ? "View" : "Review / Edit"}</button>
            </td>
          </tr>`;
        })
        .join("")
    : '<tr><td colspan="5" class="empty">No drafts yet.</td></tr>';

  const sent = sentData.items || [];
  sentBody.innerHTML = sent.length
    ? sent
        .map((o) => {
          const recipientDisplay = o.recipient_name
            ? `<b>${esc(o.recipient_name)}</b><br><small>${esc(o.recipient_email)}</small>`
            : esc(o.recipient_email);
          const replyCell =
            o.reply_status && o.reply_status !== "NONE"
              ? `<span class="badge">${esc(o.reply_status)}</span>${o.reply_snippet ? `<div class="sent-reply-preview" title="${esc(o.reply_snippet)}">${esc(o.reply_snippet)}</div>` : ""}`
              : `<span class="notif-no-response" style="margin-top:0">No response</span>`;
          return `<tr>
            <td>${recipientDisplay}</td>
            <td><b>${esc(o.subject)}</b></td>
            <td><span class="badge">${esc(o.delivery_status)}</span></td>
            <td>${replyCell}</td>
            <td>${esc(o.sent_at)}</td>
          </tr>`;
        })
        .join("")
    : '<tr><td colspan="5" class="empty">No sent emails yet.</td></tr>';

  $$(".disconnect-acc-btn").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await api(`/api/email/accounts/${btn.dataset.id}`, { method: "DELETE" });
        toast("Gmail account disconnected.");
        loadEmailCenter();
      } catch (e) {
        toast(e.message || "Could not disconnect account.");
      }
    };
  });

  $$(".edit-draft-btn").forEach((btn) => {
    btn.onclick = () => openDraftModal(Number(btn.dataset.id), accounts);
  });

  loadNotifications();
}

function renderDraftAttachmentsHtml(attachments, isSent) {
  if (!attachments || !attachments.length) {
    return isSent
      ? '<div class="muted-inline" style="margin-top:8px;font-size:11.5px">No files attached.</div>'
      : '<div class="muted-inline" style="margin-top:8px;font-size:11.5px">No attachments added yet. You can attach images, PDFs, DOCs, or any file.</div>';
  }
  return `<div class="attachment-list">${attachments
    .map(
      (a) => `<span class="attachment-chip">
        <span>${a.attachment_kind === "IMAGE" ? "🖼" : "📄"}</span>
        <b>${esc(a.filename)}</b>
        <small>${esc(formatFileSize(a.file_size))}</small>
        ${isSent ? "" : `<button type="button" class="attachment-remove" data-att-id="${a.attachment_id}" title="Remove attachment">×</button>`}
      </span>`
    )
    .join("")}</div>`;
}

async function openDraftModal(draftId, accounts) {
  let d;
  try {
    d = await api(`/api/email/drafts/${draftId}`);
  } catch (e) {
    toast(e.message || "Could not load draft.");
    return;
  }
  const isSent = d.status === "SENT";
  const isRecruitmentJob = d.activity_type === "JOB";
  let customizedAttachmentId = d.customized_resume_attachment_id || null;
  const attachments = d.attachments || [];
  $("#modalEyebrow").textContent = isSent ? "COMPLETED EMAIL (SENT)" : "EMAIL DRAFT REVIEW";
  $("#modalTitle").textContent = d.subject || "Draft";
  const accountOptions = (accounts || [])
    .map((a) => `<option value="${a.account_id}">${esc(a.email_address)}</option>`)
    .join("");

  $("#modalBody").innerHTML = `
    <form id="draftEditForm">
      <div class="profile-form-grid">
        <label style="grid-column:1/-1">Recipient Email<input type="email" id="draftRecipient" value="${esc(d.recipient_email || "")}" ${isSent ? "readonly" : "required"}></label>
        <label style="grid-column:1/-1">Subject<input type="text" id="draftSubject" value="${esc(d.subject || "")}" ${isSent ? "readonly" : "required"}></label>
        <label style="grid-column:1/-1">Body<textarea id="draftBody" rows="8" ${isSent ? "readonly" : ""}>${esc(d.body || "")}</textarea></label>
      </div>

      <div class="draft-attachments-box">
        <div class="draft-attachments-head">
          <span>Attachments (${attachments.length})</span>
          ${isSent
            ? ""
            : `<div class="draft-attach-actions">
                <button type="button" class="attach-btn" id="addImageBtn">🖼 Add Image</button>
                <button type="button" class="attach-btn" id="addFileBtn">📎 Add Doc / PDF / File</button>
                <input type="file" id="imageFileInput" accept="image/*" multiple hidden>
                <input type="file" id="docFileInput" accept=".pdf,.doc,.docx,.txt,.csv,.xls,.xlsx,.ppt,.pptx,.zip,*/*" multiple hidden>
              </div>`}
        </div>
        <div id="draftAttachmentsList">${renderDraftAttachmentsHtml(attachments, isSent)}</div>
      </div>

      ${isRecruitmentJob && !isSent ? `
      <div class="draft-attachments-box" id="customizeResumeBox" style="margin-top:12px;border-color:#c7d7fe;background:#f5f8ff">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <label style="display:flex;align-items:center;gap:8px;cursor:pointer;font-size:13px;font-weight:700;color:var(--ink)">
            <input type="checkbox" id="customizeResumeToggle" ${customizedAttachmentId ? "checked" : ""}>
            <span>Customize your resume according to the job requirements</span>
          </label>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <button type="button" class="attach-btn" id="viewCustomizedResumeBtn" ${customizedAttachmentId ? "" : "hidden"}>👁 View Customized Resume ↗</button>
            <button type="button" class="attach-btn" id="recustomizeResumeBtn" ${customizedAttachmentId ? "" : "hidden"}>↻ Re-customize</button>
          </div>
        </div>
        <div id="customizeResumeStatus" style="margin-top:6px;font-size:12px;color:var(--muted)">
          ${customizedAttachmentId
            ? "✓ Tailored resume is attached and will be sent with this email."
            : "Uses your current resume from My Resume, tailors it to this job's requirements, and attaches it to this email."}
        </div>
      </div>` : ""}

      <div class="profile-actions">
        ${isSent
          ? `<span class="badge">✓ Activity completed · Sent ${esc(d.sent_at || "")}</span>`
          : `<button type="submit" class="secondary-btn">Save Changes</button>
             ${d.draft_stage === "REJECTED" ? `<span class="badge">REJECTED</span>` : `<button type="button" class="btn-danger" id="rejectDraftBtn">Reject</button>`}
             <button type="button" class="primary-btn" id="approveDraftBtn">${d.draft_stage === "REJECTED" ? "Re-approve Draft" : "Approve Draft"}</button>
             ${d.status === "APPROVED" && d.draft_stage !== "REJECTED"
               ? accountOptions
                 ? `<select id="sendAccountSelect">${accountOptions}</select><button type="button" class="primary-btn" id="sendDraftBtn">Send via Gmail</button>`
                 : `<span class="muted-inline" style="font-size:12px">Connect a Gmail account in Email Center to send this approved draft.</span>`
               : ""}`}
      </div>
    </form>
  `;
  $("#detailModal").classList.add("show");

  if (isSent) return;

  async function refreshAttachmentList() {
    const res = await api(`/api/email/drafts/${draftId}/attachments`);
    const items = res.items || [];
    const headSpan = $(".draft-attachments-head > span");
    if (headSpan) headSpan.textContent = `Attachments (${items.length})`;
    const container = $("#draftAttachmentsList");
    if (container) container.innerHTML = renderDraftAttachmentsHtml(items, false);
    if (customizedAttachmentId && !items.some((a) => Number(a.attachment_id) === Number(customizedAttachmentId))) {
      customizedAttachmentId = null;
      syncCustomizeResumeUi(false, "Customized resume removed. Check the box to generate and attach a tailored resume.");
    }
    bindAttachmentRemoveButtons();
  }

  function syncCustomizeResumeUi(attached, statusText) {
    const toggle = $("#customizeResumeToggle");
    const viewBtn = $("#viewCustomizedResumeBtn");
    const recustBtn = $("#recustomizeResumeBtn");
    const statusEl = $("#customizeResumeStatus");
    if (toggle) toggle.checked = Boolean(attached);
    if (viewBtn) viewBtn.hidden = !attached;
    if (recustBtn) recustBtn.hidden = !attached;
    if (statusEl && statusText) statusEl.textContent = statusText;
  }

  async function runCustomizeResume() {
    const toggle = $("#customizeResumeToggle");
    const viewBtn = $("#viewCustomizedResumeBtn");
    const recustBtn = $("#recustomizeResumeBtn");
    if (toggle) toggle.disabled = true;
    if (viewBtn) viewBtn.disabled = true;
    if (recustBtn) recustBtn.disabled = true;
    syncCustomizeResumeUi(Boolean(customizedAttachmentId), "Customizing your resume for this job requirement…");
    try {
      const res = await api(`/api/email/drafts/${draftId}/customize-resume`, { method: "POST" });
      customizedAttachmentId = res.attachment?.attachment_id || null;
      syncCustomizeResumeUi(
        Boolean(customizedAttachmentId),
        `✓ Tailored resume attached (${res.attachment?.filename || "customized.pdf"}) via ${res.ai_model || "AI"}.`
      );
      toast("✓ Customized resume attached to draft!");
      await refreshAttachmentList();
    } catch (err) {
      syncCustomizeResumeUi(
        Boolean(customizedAttachmentId),
        err.message || "Could not customize resume."
      );
      toast(err.message || "Could not customize resume.");
    } finally {
      if (toggle) toggle.disabled = false;
      if (viewBtn) viewBtn.disabled = false;
      if (recustBtn) recustBtn.disabled = false;
    }
  }

  $("#customizeResumeToggle")?.addEventListener("change", async (e) => {
    if (e.target.checked) {
      await runCustomizeResume();
    } else {
      try {
        await api(`/api/email/drafts/${draftId}/customized-resume`, { method: "DELETE" });
        customizedAttachmentId = null;
        syncCustomizeResumeUi(false, "Customized resume detached. Check the box anytime to re-attach.");
        toast("Customized resume detached.");
        await refreshAttachmentList();
      } catch (err) {
        e.target.checked = true;
        toast(err.message || "Could not detach customized resume.");
      }
    }
  });

  $("#recustomizeResumeBtn")?.addEventListener("click", runCustomizeResume);
  $("#viewCustomizedResumeBtn")?.addEventListener("click", () => {
    window.open(`/api/email/drafts/${draftId}/customized-resume/view`, "_blank", "noopener");
  });

  function bindAttachmentRemoveButtons() {
    $$(".attachment-remove").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await api(`/api/email/drafts/${draftId}/attachments/${btn.dataset.attId}`, {
            method: "DELETE",
          });
          toast("Attachment removed.");
          await refreshAttachmentList();
        } catch (err) {
          toast(err.message || "Could not remove attachment.");
        }
      };
    });
  }

  async function uploadFiles(fileList, kind) {
    const files = [...(fileList || [])];
    if (!files.length) return;
    let uploaded = 0;
    for (const file of files) {
      try {
        const b64 = await readFileAsBase64(file);
        await api(`/api/email/drafts/${draftId}/attachments`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            filename: file.name,
            content_type: file.type || "application/octet-stream",
            data_base64: b64,
            attachment_kind: kind,
          }),
        });
        uploaded += 1;
      } catch (err) {
        toast(`Failed to attach ${file.name}: ${err.message}`);
      }
    }
    if (uploaded) {
      toast(`✓ Attached ${uploaded} file${uploaded === 1 ? "" : "s"}.`);
      await refreshAttachmentList();
    }
  }

  bindAttachmentRemoveButtons();

  $("#addImageBtn")?.addEventListener("click", () => $("#imageFileInput")?.click());
  $("#addFileBtn")?.addEventListener("click", () => $("#docFileInput")?.click());

  $("#imageFileInput")?.addEventListener("change", async (e) => {
    await uploadFiles(e.target.files, "IMAGE");
    e.target.value = "";
  });

  $("#docFileInput")?.addEventListener("change", async (e) => {
    await uploadFiles(e.target.files, "FILE");
    e.target.value = "";
  });

  $("#draftEditForm").onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api(`/api/email/drafts/${draftId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          recipient_email: $("#draftRecipient").value.trim(),
          subject: $("#draftSubject").value.trim(),
          body: $("#draftBody").value,
        }),
      });
      toast("✓ Draft saved.");
      loadEmailCenter();
    } catch (err) {
      toast(err.message || "Could not save draft.");
    }
  };

  $("#rejectDraftBtn")?.addEventListener("click", async () => {
    const btn = $("#rejectDraftBtn");
    if (btn) btn.disabled = true;
    try {
      await api(`/api/email/drafts/${draftId}/reject`, { method: "POST" });
      toast("Draft marked as rejected.");
      openDraftModal(draftId, accounts);
      loadEmailCenter();
      loadDashboard();
    } catch (err) {
      toast(err.message || "Could not reject draft.");
      if (btn) btn.disabled = false;
    }
  });

  $("#approveDraftBtn")?.addEventListener("click", async () => {
    const btn = $("#approveDraftBtn");
    if (btn) btn.disabled = true;
    try {
      // Save any pending edits before approving so nothing is lost
      await api(`/api/email/drafts/${draftId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          recipient_email: $("#draftRecipient").value.trim(),
          subject: $("#draftSubject").value.trim(),
          body: $("#draftBody").value,
        }),
      });
      await api(`/api/email/drafts/${draftId}/approve`, { method: "POST" });
      toast("✓ Draft approved and ready to send.");
      openDraftModal(draftId, accounts);
      loadEmailCenter();
      loadDashboard();
    } catch (err) {
      toast(err.message || "Could not approve draft.");
      if (btn) btn.disabled = false;
    }
  });

  $("#sendDraftBtn")?.addEventListener("click", async () => {
    const btn = $("#sendDraftBtn");
    if (btn) btn.disabled = true;
    try {
      const accountId = Number($("#sendAccountSelect").value);
      await api(`/api/email/drafts/${draftId}/send`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ account_id: accountId }),
      });
      toast("✓ Activity completed! Email sent.");
      $("#detailModal").classList.remove("show");
      loadEmailCenter();
      loadDashboard();
      loadNotifications();
    } catch (err) {
      toast(err.message || "Failed to send email.");
      if (btn) btn.disabled = false;
    }
  });
}

$("#selectJobsForOutreach")?.addEventListener("click", async () => {
  const ids = [...selectedJobIds];
  if (!ids.length) return toast("Check at least one job card first.");
  try {
    for (const id of ids) {
      await api(`/api/jobs/${id}/activity`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: "SELECTED" }),
      });
    }
    selectedJobIds.clear();
    toast(`${ids.length} job(s) saved to My Activity.`);
    nav("my-activity");
  } catch (e) {
    toast(e.message || "Could not save selected jobs.");
  }
});

$("#selectLeadsForOutreach")?.addEventListener("click", async () => {
  const ids = [...selectedLeadIds];
  if (!ids.length) return toast("Check at least one business lead card first.");
  try {
    for (const id of ids) {
      await api(`/api/leads/${id}/activity`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: "SELECTED" }),
      });
    }
    selectedLeadIds.clear();
    toast(`${ids.length} lead(s) saved to My Activity.`);
    nav("my-activity");
  } catch (e) {
    toast(e.message || "Could not save selected leads.");
  }
});

$("#generateSelectedDraftsBtn")?.addEventListener("click", async () => {
  const btn = $("#generateSelectedDraftsBtn");
  try {
    const data = await api("/api/activity?status=SELECTED");
    const jobActIds = (data.jobs || []).map((j) => j.activity_id);
    const leadActIds = (data.leads || []).map((l) => l.activity_id);
    if (!jobActIds.length && !leadActIds.length) {
      return toast("No SELECTED opportunities found in My Activity.");
    }
    const total = jobActIds.length + leadActIds.length;
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Drafting…";
    }
    beginDraftingIndicator(`${total} email${total === 1 ? "" : "s"}`);

    let created = 0;
    let missing = 0;
    if (jobActIds.length) {
      const r = await api("/api/email/drafts/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ activity_type: "JOB", activity_ids: jobActIds, email_type: "RECRUITER_OUTREACH" }),
      });
      created += (r.drafts || []).length;
      missing += (r.missing_email || []).length;
    }
    if (leadActIds.length) {
      const r = await api("/api/email/drafts/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ activity_type: "LEAD", activity_ids: leadActIds, email_type: "B2B_BUYER_OUTREACH" }),
      });
      created += (r.drafts || []).length;
      missing += (r.missing_email || []).length;
    }
    const msg = `Drafting completed (${created} draft${created === 1 ? "" : "s"} ready${missing ? ` · ${missing} missing email` : ""})`;
    finishDraftingIndicator(true, msg);
    toast(`✓ ${msg}`);
    nav("email-center");
  } catch (e) {
    finishDraftingIndicator(false, `Drafting failed: ${e.message || "Error generating drafts"}`);
    toast(e.message || "Could not generate email drafts.");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Generate Email Drafts";
    }
  }
});

async function loadValidation() {
  const status = $("#validationStatusFilter")?.value || "ALL";
  const mode = $("#validationModeFilter")?.value || "ALL";
  const body = $("#validationTableBody");
  if (!body) return;
  try {
    const data = await api(
      `/api/validation?status=${encodeURIComponent(status)}&search_mode=${encodeURIComponent(mode)}`
    );
    const s = data.summary || {};
    $("#valTotalCount").textContent = s.total ?? 0;
    $("#valValidCount").textContent = s.valid ?? 0;
    $("#valReviewCount").textContent = s.needs_review ?? 0;
    $("#valInvalidCount").textContent = s.invalid ?? 0;
    const items = data.items || [];
    if (!items.length) {
      body.innerHTML = `<tr><td colspan="6" class="empty">No match validation records found.</td></tr>`;
      return;
    }
    body.innerHTML = items
      .map((r) => {
        const checks = [
          r.industry_match ? "Industry ✓" : "Industry ✗",
          r.location_match ? "Location ✓" : "Location ✗",
          r.intent_match ? "Intent ✓" : "Intent ✗",
          r.role_match ? "Role ✓" : "Role ✗",
        ].join(" · ");
        const evidence = toList(r.matched_evidence).join(", ");
        const actions =
          r.match_status === "NEEDS_REVIEW"
            ? `<button class="secondary-btn val-review-btn" data-id="${r.validation_id}" data-decision="APPROVED">Approve</button>
               <button class="secondary-btn val-review-btn" data-id="${r.validation_id}" data-decision="REJECTED">Reject</button>`
            : esc(r.review_decision || r.validator_engine || "—");
        return `
          <tr>
            <td><b>${esc(r.original_query)}</b><br><small>${esc(r.linkedin_author || "—")} · ${esc(r.search_mode)}</small></td>
            <td><span class="badge">${esc(r.match_status)}</span></td>
            <td><b>${esc(r.match_score)}</b>/100</td>
            <td><small>${esc(checks)}</small></td>
            <td>${esc(r.reason || "—")}${evidence ? `<br><small>Evidence: ${esc(evidence)}</small>` : ""}</td>
            <td>${actions}</td>
          </tr>`;
      })
      .join("");
    $$(".val-review-btn").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await api(`/api/validation/${btn.dataset.id}/review`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ decision: btn.dataset.decision }),
          });
          toast(`Validation marked ${btn.dataset.decision}.`);
          loadValidation();
        } catch (e) {
          toast(e.message || "Could not update validation status.");
        }
      };
    });
  } catch (e) {
    body.innerHTML = `<tr><td colspan="6" class="empty">${esc(e.message || "Failed to load validation records.")}</td></tr>`;
  }
}

$("#refreshValidationBtn")?.addEventListener("click", loadValidation);
$("#validationStatusFilter")?.addEventListener("change", loadValidation);
$("#validationModeFilter")?.addEventListener("change", loadValidation);

$("#refreshSearchHistory")?.addEventListener("click", loadSearchHistory);
$("#myActivityStatus")?.addEventListener("change", loadMyActivity);
$("#refreshEmailCenter")?.addEventListener("click", loadEmailCenter);
$("#connectGmailBtn")?.addEventListener("click", async () => {
  try {
    const data = await api("/api/email/accounts/connect");
    if (data.auth_url) window.location.href = data.auth_url;
  } catch (e) {
    toast(e.message || "Google OAuth is not configured yet.");
  }
});

(async function initWorkspace() {
  try {
    const res = await fetch("/api/auth/me", { credentials: "same-origin" });
    if (!res.ok) {
      window.location.replace("/login");
      return;
    }
    const user = await res.json();
    applyUserToChrome(user);
    loadDashboard();
    loadNotifications();
    setInterval(loadStatus, 6000);
    setInterval(loadNotifications, 30000);

    const params = new URLSearchParams(window.location.search);
    if (params.get("gmail") === "connected") {
      toast("✓ Gmail account connected successfully!");
      nav("email-center");
      window.history.replaceState({}, document.title, window.location.pathname);
    } else if (params.get("gmail") === "error") {
      toast("Gmail connection was cancelled or failed. Please try again.");
      nav("email-center");
      window.history.replaceState({}, document.title, window.location.pathname);
    }
  } catch {
    window.location.replace("/login");
  }
})();
