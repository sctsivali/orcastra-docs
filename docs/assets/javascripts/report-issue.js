// The "Report an Issue" page (support/report-an-issue.md) and the "Report it" link at the foot of
// every page. Nothing is sent from the docs site: the form only builds the address of the matching
// GitHub form, the forum or GitHub's private vulnerability report, and opens it.
(function () {
  "use strict";

  var REPO = "https://github.com/sctsivali/orcastra-cmp";
  var FORUM = "https://discourse.orca.id";
  // Field ids of the issue forms in the repository's .github/ISSUE_TEMPLATE.
  var ROUTES = {
    bug: { template: "bug_report.yml", prefix: "[Bug]: ", needsTitle: true },
    feature: { template: "feature_request.yml", prefix: "[Feature]: ", needsTitle: true },
    docs: { template: "docs_problem.yml", prefix: "[Docs]: ", needsTitle: true },
    question: { forum: true },
    security: { advisory: true },
  };
  var MAX_TITLE = 120;
  var MAX_PAGE = 300;

  // A page address only if it is a plain http(s) URL of a reasonable length.
  function cleanPage(value) {
    if (!value) return "";
    try {
      var url = new URL(value);
      if (url.protocol !== "https:" && url.protocol !== "http:") return "";
      url.hash = "";
      var text = url.toString();
      return text.length <= MAX_PAGE ? text : "";
    } catch (error) {
      return "";
    }
  }

  function clean(value, max) {
    return String(value || "").replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim().slice(0, max);
  }

  function destination(kind, title, page) {
    var route = ROUTES[kind];
    if (!route) return null;
    if (route.advisory) return REPO + "/security/advisories/new";
    if (route.forum) return title ? FORUM + "/new-topic?title=" + encodeURIComponent(title) : FORUM;
    var query = "template=" + encodeURIComponent(route.template) + "&title=" + encodeURIComponent(route.prefix + title);
    if (kind === "docs" && page) query += "&page=" + encodeURIComponent(page);
    return REPO + "/issues/new?" + query;
  }

  function describe(kind) {
    var route = ROUTES[kind] || {};
    if (route.advisory) return "Opens GitHub's private vulnerability report for Orcastra.";
    if (route.forum) return "Opens a new topic on the community forum.";
    return "Opens a new GitHub issue in sctsivali/orcastra-cmp for you to review and submit.";
  }

  function setupForm(form) {
    if (form.dataset.ready) return;
    form.dataset.ready = "1";
    var title = form.querySelector("#report-title");
    var page = form.querySelector("#report-page");
    var error = form.querySelector("#report-error");
    var where = form.querySelector("#report-destination");
    var fields = form.querySelectorAll("[data-kinds]");

    var params = new URLSearchParams(window.location.search);
    var fromLink = cleanPage(params.get("page"));
    if (page && fromLink) page.value = fromLink;
    var asked = params.get("kind");
    if (asked && ROUTES[asked]) {
      var radio = form.querySelector('input[name="kind"][value="' + asked + '"]');
      if (radio) radio.checked = true;
    } else if (fromLink) {
      var docs = form.querySelector('input[name="kind"][value="docs"]');
      if (docs) docs.checked = true;
    }

    function kind() {
      var checked = form.querySelector('input[name="kind"]:checked');
      return checked ? checked.value : "bug";
    }

    function sync() {
      var current = kind();
      fields.forEach(function (field) {
        field.hidden = field.getAttribute("data-kinds").split(" ").indexOf(current) === -1;
      });
      title.required = Boolean(ROUTES[current] && ROUTES[current].needsTitle);
      error.hidden = true;
      where.textContent = describe(current);
    }

    // Only a change of kind re-lays the form out. A text field fires "change" as it loses focus,
    // which is the moment a click on the button starts: moving anything then makes the click miss.
    form.addEventListener("change", function (event) {
      if (event.target && event.target.name === "kind") sync();
    });
    form.addEventListener("input", function () {
      error.hidden = true;
    });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var current = kind();
      var text = clean(title.value, MAX_TITLE);
      if (ROUTES[current].needsTitle && !text) {
        error.textContent = "Give the report a title first.";
        error.hidden = false;
        title.focus();
        return;
      }
      var pageValue = page ? cleanPage(page.value.trim()) : "";
      if (current === "docs" && page && page.value.trim() && !pageValue) {
        error.textContent = "The page must be a web address starting with https://.";
        error.hidden = false;
        page.focus();
        return;
      }
      var url = destination(current, current === "security" ? "" : text, pageValue);
      if (!url) return;
      // A new tab keeps this page, and what was typed, if the person needs to sign in first. A
      // link click inside the submit is a user gesture, so no popup blocker stops it, and
      // noopener keeps GitHub's page from reaching back into this one.
      var link = document.createElement("a");
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      document.body.appendChild(link);
      link.click();
      link.remove();
    });
    sync();
  }

  // The footer link on every page carries the page it was clicked on.
  function setupFooterLinks() {
    document.querySelectorAll("a[data-report-issue]").forEach(function (link) {
      var here = cleanPage(window.location.href.split("?")[0]);
      if (!here) return;
      var target = new URL(link.getAttribute("href"), window.location.href);
      target.searchParams.set("page", here);
      link.setAttribute("href", target.toString());
    });
  }

  function init() {
    setupFooterLinks();
    var form = document.getElementById("report-issue");
    if (form) setupForm(form);
  }

  // Material's instant navigation swaps pages without a load event; document$ fires on each.
  if (window.document$ && typeof window.document$.subscribe === "function") {
    window.document$.subscribe(init);
  } else if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
