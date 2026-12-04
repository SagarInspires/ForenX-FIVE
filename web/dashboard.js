let investigations = [];
let unassignedCount = 0;
let openedCase = null;
let routeQueue = Promise.resolve();

function casePath(id) {
  return "#case/" + (id || "unassigned");
}

function caseFeedback(message, error = false) {
  $("caseFeedback").textContent = message;
  $("caseFeedback").dataset.error = String(error);
}

async function refreshInvestigations() {
  const [cases, evidence] = await Promise.all([request("/api/investigations"), request("/api/cases")]);
  investigations = cases;
  unassignedCount = evidence.filter(item => !item.investigation_id).length;
  renderInvestigations();
}

function renderInvestigations() {
  const search = $("caseSearch").value.trim().toLowerCase();
  const kind = $("caseStatus").value;
  const rows = investigations.filter(row =>
    (kind === "all" || Boolean(row.archived) === (kind === "archived")) &&
    (row.name.toLowerCase().includes(search) || row.id.includes(search))
  );
  const list = $("caseList");
  list.replaceChildren();
  for (const row of rows) {
    const entry = element("article");
    const heading = element("h3", row.name);
    const meta = element("div");
    meta.className = "case-entry-meta";
    const count = row.evidence_count;
    meta.append(element("span", count + (count === 1 ? " evidence file" : " evidence files")),
      element("code", row.id));
    if (row.archived) meta.append(element("span", "Archived"));
    if (row.investigator) meta.append(element("span", row.investigator));
    const body = element("div");
    body.append(heading, meta);
    if (row.description) body.append(element("p", row.description));

    const actions = element("div");
    actions.className = "case-entry-actions";
    const open = element("a", "Open case");
    open.href = casePath(row.id);
    open.className = "case-open";
    open.setAttribute("aria-label", "Open case: " + row.name);
    const archive = element("button", row.archived ? "Restore" : "Archive");
    archive.addEventListener("click", async () => {
      archive.disabled = true;
      try {
        await request("/api/investigations/" + row.id + "/archive", {archived: !row.archived});
        await refreshInvestigations();
        caseFeedback(row.archived ? "Case restored." : "Case archived.");
      } catch (error) {
        caseFeedback(error.message, true);
        archive.disabled = false;
      }
    });
    actions.append(open, archive);
    entry.append(body, actions);
    list.append(entry);
  }
  if (unassignedCount && kind !== "archived" && "unassigned evidence".includes(search)) {
    const entry = element("article");
    const body = element("div");
    body.append(element("h3", "Unassigned evidence"),
      element("p", unassignedCount + (unassignedCount === 1 ? " existing evidence file" : " existing evidence files")));
    const open = element("a", "Open evidence");
    open.href = casePath("");
    open.className = "case-open";
    entry.append(body, open);
    list.append(entry);
  }
  if (!list.childElementCount) {
    list.append(element("p", search ? "No cases match your search."
      : kind === "archived" ? "No archived cases." : "No cases yet. Create a case to begin."));
  }
}

async function loadInvestigation(id) {
  $("investigation").value = id;
  current = active = selected = bitmap = null;
  $("inputVideo").pause();
  $("outputVideo").pause();
  $("videoViews").hidden = $("views").hidden = $("selectionBar").hidden = $("record").hidden = $("downloads").hidden = true;
  $("empty").hidden = false;
  $("controls").disabled = true;
  for (const panel of [$("videoTools"), $("stabilization")]) {
    const button = panelButtons.get(panel);
    if (button) button.hidden = true;
    if (activePanel === panel) showPanel(panelButtons.keys().next().value);
  }
  refreshToolPicker();
  setWorkspacePane("viewer");
  $("history").replaceChildren(element("p", "No processing records."));
  $("evidence").replaceChildren();
  $("viewNote").textContent = "Select or import evidence.";
  const rows = await refreshCases();
  if (rows.length) await openCase(rows[0].id);
  $("controls").disabled = !active || !bitmap;
}

function showDirectory(message = "") {
  const focus = !$("workspace").hidden;
  $("workspace").hidden = $("workspaceActions").hidden = true;
  $("dashboard").hidden = false;
  $("inputVideo").pause();
  $("outputVideo").pause();
  if (message) caseFeedback(message, true);
  if (focus) $("casesTitle").focus();
  document.title = "ForenX FIVE";
}

async function route(hash) {
  if (hash !== location.hash) return;
  if (!hash.startsWith("#case/")) {
    showDirectory();
    await refreshInvestigations();
    return;
  }
  await studioIdle;
  if (hash !== location.hash) return;
  await refreshInvestigations();
  if (hash !== location.hash) return;
  const key = hash.slice(6);
  const legacy = key === "unassigned";
  const row = investigations.find(item => item.id === key);
  if (!row && (!legacy || !unassignedCount)) {
    showDirectory("That case is unavailable.");
    return;
  }
  const id = legacy ? "" : row.id;
  if (openedCase !== id) {
    if (!legacy) await request("/api/investigations/" + id + "/access", {});
    await loadInvestigation(id);
    openedCase = id;
  }
  if (hash !== location.hash) return;
  const name = legacy ? "Unassigned evidence" : row.name;
  $("workspaceCase").textContent = name;
  $("importAction").hidden = Boolean(row?.archived);
  $("dashboard").hidden = true;
  $("workspace").hidden = $("workspaceActions").hidden = false;
  document.title = name + " | ForenX FIVE";
  $("workspaceCase").focus();
  fit();
  draw();
}

function queueRoute() {
  const hash = location.hash;
  routeQueue = routeQueue.then(() => route(hash)).catch(error => showDirectory(error.message));
}

window.addEventListener("hashchange", queueRoute);
$("caseSearch").addEventListener("input", renderInvestigations);
$("caseStatus").addEventListener("change", renderInvestigations);
$("newCase").addEventListener("click", () => {
  $("caseFormFeedback").textContent = "";
  $("newCaseDialog").showModal();
});
$("cancelCase").addEventListener("click", () => $("newCaseDialog").close());
$("caseForm").addEventListener("submit", async event => {
  event.preventDefault();
  $("saveCase").disabled = true;
  try {
    await request("/api/investigations", Object.fromEntries(new FormData(event.target)));
    event.target.reset();
    $("newCaseDialog").close();
    $("caseSearch").value = "";
    $("caseStatus").value = "active";
    await refreshInvestigations();
    caseFeedback("Case created.");
  } catch (error) {
    if ($("newCaseDialog").open) $("caseFormFeedback").textContent = error.message;
    else caseFeedback(error.message, true);
  } finally {
    $("saveCase").disabled = false;
  }
});
$("verifyAudit").addEventListener("click", () => execute("Verifying evidence…", async () => {
  const result = await request(caseURL() + "/verify");
  $("record").hidden = false;
  setWorkspacePane("viewer");
  $("record").replaceChildren(element("h2", "Audit verification"),
    element("p", result.valid ? result.entries + " entries verified." : result.errors.join(" ")),
    element("p", "Audit head " + result.head));
}));
queueRoute();

request("/api/auth/session").then(session => {
  if (session.email) {
    $("signedInEmail").textContent = session.email;
    $("sessionActions").hidden = false;
    $("temporaryStorage").hidden = !session.temporaryStorage;
  }
}).catch(error => caseFeedback(error.message, true));

$("signOut").addEventListener("click", async () => {
  $("signOut").disabled = true;
  try {
    await request("/api/auth/logout", {});
    location.replace("/login");
  } catch (error) {
    if ($("workspace").hidden) caseFeedback(error.message, true);
    else status(error.message, true);
    $("signOut").disabled = false;
  }
});
