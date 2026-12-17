---
title: Report an Issue
hide:
  - toc
---

# Report an Issue

Found a bug, a problem on one of these pages, or have an idea for Orcastra? Pick what kind of
report it is, give it a title, and continue on GitHub. GitHub opens the matching form with what you
entered already filled in.

Nothing is sent from this page. You review the report and submit it on GitHub, which needs a GitHub
account.

<form id="report-issue" class="orcastra-report" novalidate>
  <fieldset>
    <legend>What kind of report is it?</legend>
    <label class="orcastra-report__kind">
      <input type="radio" name="kind" value="bug" checked>
      <span><strong>A bug in Orcastra</strong><br>
      The dashboard, the installer or the API does not work as these pages say it should.</span>
    </label>
    <label class="orcastra-report__kind">
      <input type="radio" name="kind" value="feature">
      <span><strong>A feature request</strong><br>
      Something Orcastra should do but does not yet.</span>
    </label>
    <label class="orcastra-report__kind">
      <input type="radio" name="kind" value="docs">
      <span><strong>A problem on these pages</strong><br>
      A page is wrong, unclear, out of date or missing a step.</span>
    </label>
    <label class="orcastra-report__kind">
      <input type="radio" name="kind" value="question">
      <span><strong>A question</strong><br>
      How to do something. Asked on the community forum, where the answer helps the next person too.</span>
    </label>
    <label class="orcastra-report__kind">
      <input type="radio" name="kind" value="security">
      <span><strong>A security vulnerability</strong><br>
      Reported privately to the maintainers, never as a public issue.</span>
    </label>
  </fieldset>

  <div class="orcastra-report__field" data-kinds="bug feature docs question">
    <label for="report-title">Title</label>
    <input id="report-title" name="title" type="text" maxlength="120" autocomplete="off"
           aria-describedby="report-title-hint">
    <p id="report-title-hint" class="orcastra-report__hint">One line that says what happens, for
    example "The instance list stays empty after upgrading to 1.0.2".</p>
  </div>

  <div class="orcastra-report__field" data-kinds="docs">
    <label for="report-page">Page</label>
    <input id="report-page" name="page" type="url" maxlength="300" autocomplete="off"
           placeholder="https://docs.orcastra.io/en/latest/..." aria-describedby="report-page-hint">
    <p id="report-page-hint" class="orcastra-report__hint">The page the problem is on. Filled in
    when you come here from a page's "Report it" link.</p>
  </div>

  <div class="orcastra-report__field" data-kinds="security">
    <p class="orcastra-report__hint">Do not put any detail of the vulnerability in a public issue,
    a forum post or a chat. GitHub's private report reaches the maintainers only. If you cannot use
    GitHub, email <a href="mailto:dev@orca.id">dev@orca.id</a> instead.</p>
  </div>

  <button type="submit" class="md-button md-button--primary">Continue on GitHub &rarr;</button>
  <p id="report-destination" class="orcastra-report__hint" aria-live="polite"></p>
  <p id="report-error" class="orcastra-report__error" role="alert" hidden></p>
</form>

<noscript>
  <div class="admonition note">
    <p class="admonition-title">This form needs JavaScript</p>
    <p>Open the matching form directly:</p>
    <ul>
      <li><a href="https://github.com/sctsivali/orcastra-cmp/issues/new?template=bug_report.yml">Report a bug in Orcastra</a></li>
      <li><a href="https://github.com/sctsivali/orcastra-cmp/issues/new?template=feature_request.yml">Request a feature</a></li>
      <li><a href="https://github.com/sctsivali/orcastra-cmp/issues/new?template=docs_problem.yml">Report a problem on these pages</a></li>
      <li><a href="https://discourse.orca.id">Ask a question on the community forum</a></li>
      <li><a href="https://github.com/sctsivali/orcastra-cmp/security/advisories/new">Report a security vulnerability privately</a></li>
    </ul>
  </div>
</noscript>

## What happens next

Maintainers read new issues, label them and may ask for more detail. Reports with exact steps,
the Orcastra version and what you expected to happen are fixed fastest. Before you report, check
the [Troubleshooting](../operations/troubleshooting.md) page and search the
[existing issues](https://github.com/sctsivali/orcastra-cmp/issues?q=is%3Aissue).

Remove passwords, tokens, keys and private addresses from anything you paste.
