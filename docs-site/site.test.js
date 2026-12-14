import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const customerFiles = [
  '../README.md',
  '../docs/quickstart.md',
  '../docs/releasing.md',
  '../docs/deployment.md',
  '../docs/README.md',
  '../AGENTS.md',
  '../CLAUDE.md',
  '../site/index.html',
  '../site/private-meeting-ai/index.html',
  '../site/analyst-lenses/index.html',
  '../site/blog/index.html',
  '../site/blog/live-meeting-ai-enterprise-gate/index.html',
  '../site/fireflies-alternative/index.html',
  '../site/granola-alternative/index.html',
  '../site/otter-alternative/index.html',
  '../site/vs-meetily/index.html',
  '../site/open-source-meeting-assistants/index.html',
  '../site/vs-anarlog/index.html',
  '../site/fathom-alternative/index.html',
  '../site/read-ai-alternative/index.html',
  '../site/gong-and-backchannel/index.html',
  '../site/vs-clari-copilot/index.html',
  '../site/teams-premium-alternative/index.html',
  '../site/plaud-alternative/index.html',
  '../site/releases/v0.1.0/index.html',
  '../site/releases/v0.1.1/index.html',
  '../site/releases/v0.2.0/index.html',
  '../site/releases/v0.2.1/index.html',
  '../site/releases/v0.2.2/index.html',
  '../site/releases/v0.2.3/index.html',
  '../site/releases/v0.2.4/index.html',
  '../site/releases/v0.2.5/index.html',
  '../site/llms.txt',
  '../site/sitemap.xml',
  '../.github/release-notes/v0.1.1.md',
  '../.github/release-notes/v0.2.0.md',
  '../.github/release-notes/v0.2.1.md',
  '../.github/release-notes/v0.2.2.md',
  '../.github/release-notes/v0.2.3.md',
  '../.github/release-notes/v0.2.4.md',
  '../.github/release-notes/v0.2.5.md',
];
const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');
const customerContent = customerFiles.map((path) => [path, read(path)]);
const portal = 'https://downloads.backchannel.page/';

const html = readFileSync(new URL('../site/index.html', import.meta.url), 'utf8');
const seededAgents = read('../backend/app/services/seed_agents.py')
  .split('SEED_CONFIGS = [')[1]
  .split('async def seed_agent_configs')[0];
const marker = 'var form = document.getElementById("interest-form")';
const markerAt = html.indexOf(marker);
const scriptStart = html.lastIndexOf('<script>', markerAt) + '<script>'.length;
const scriptEnd = html.indexOf('</script>', markerAt);
const interestScript = html.slice(scriptStart, scriptEnd);

test('homepage release highlights, links and metadata agree with the app version', () => {
  const [, version] = read('../backend/app/release_notes.py').match(/^APP_VERSION = "([^"]+)"/m);
  const path = `/releases/v${version}/`;
  const graph = JSON.parse(html.match(/<script type="application\/ld\+json">([\s\S]+?)<\/script>/)[1]);
  const app = graph['@graph'].find(item => item['@type'] === 'SoftwareApplication');
  assert.equal(app.softwareVersion, version);
  assert.equal(app.releaseNotes, `https://backchannel.page${path}`);
  assert.ok(read(`../site${path}index.html`).includes(`Backchannel v${version}`));
  const hero = html.split('<section class="hero">')[1].split('</section>')[0];
  assert.ok(hero.includes(`href="${path}"`));
  const highlights = [...html.matchAll(/\bnew in\s+v(\d+\.\d+\.\d+)/gi)];
  assert.deepEqual(highlights.map(match => match[1]), [version]);
});

test('public agent crew matches the shipped defaults and triggers', () => {
  const section = html.split('<section id="agents"')[1].split('</section>')[0];
  const slugs = [...section.matchAll(/<code>([^<]+)<\/code>/g)].map((match) => match[1]);
  const defaults = [...seededAgents.matchAll(/"slug": "([^"]+)"/g)].map((match) => match[1]);
  const modelIds = [...seededAgents.matchAll(/"model_id": "([^"]*)"/g)]
    .map((match) => match[1]);

  assert.deepEqual(slugs, defaults);
  assert.equal(modelIds.length, defaults.length);
  assert.ok(modelIds.every((modelId) => modelId === ''));
  assert.match(section, /consolidated_analyst[\s\S]*Every 40s \+ final pass/);
  assert.match(section, /objection_handler[\s\S]*Every 10s over the last 90s/);
  assert.match(section, /synthesizer[\s\S]*New or updated insights; 75s cooldown, 120s fallback/);
  assert.match(section, /opportunity_specialist[\s\S]*New opportunities; 55s cooldown \+ final match/);
  assert.match(section, /strategic_signals[\s\S]*Every 45s during the call/);
  for (const slug of ['brief_meeting_lens', 'brief_discovery_lens', 'brief_arbiter']) {
    assert.match(section, new RegExp(`${slug}[\\s\\S]*At call end or on demand`));
  }
});

test('architecture diagrams use the seeded live intervals and the same public asset', () => {
  const diagram = read('../architecture.svg');
  assert.equal(read('../site/assets/architecture.svg'), diagram);
  const animated = read('../docs/architecture/backchannel-architecture.svg');
  for (const [slug, label] of [
    ['consolidated_analyst', 'Consolidated Analyst'],
    ['objection_handler', 'Objection Handler'],
    ['strategic_signals', 'Strategic Signals'],
  ]) {
    const agent = seededAgents.split('"slug": "' + slug + '"')[1].split('"slug":')[0];
    const seconds = agent.match(/"interval_seconds": (\d+)/)[1];
    for (const source of [diagram, animated]) {
      assert.match(source.replaceAll('&#183;', ' '), new RegExp(label + '[^<\\d]*' + seconds + '\\s*s\\b'));
    }
  }
});

function graphFor(page) {
  const data = page.match(/<script type="application\/ld\+json">([\s\S]+?)<\/script>/);
  return JSON.parse(data[1])['@graph'];
}

function plainText(markup) {
  return markup.replace(/<[^>]+>/g, '').replaceAll('&quot;', '"').replaceAll('&amp;', '&').trim();
}

test('comparison pages are linked, cite sources and publish the visible FAQ', () => {
  const hub = read('../site/open-source-meeting-assistants/index.html');
  const paths = customerFiles.filter(path =>
    /\/(?:[^/]+-alternative|vs-[^/]+|gong-and-backchannel|open-source-meeting-assistants)\/index.html$/.test(path));
  assert.ok(paths.length >= 12);
  for (const path of paths) {
    const page = read(path);
    if (page !== hub) {
      assert.ok(hub.includes('href="/' + path.split('/').at(-2) + '/"'), path);
    }
    const copy = page.split('<main>')[1].split('</main>')[0];
    assert.match(copy, /<a href="https:\/\/(?!downloads\.backchannel\.page|github\.com\/talberthoule\/)/, path);
    const faq = graphFor(page).find(item => item['@type'] === 'FAQPage');
    const visible = [...copy.matchAll(/<div class="faq-item">\s*<h3>(.*?)<\/h3>\s*<p>(.*?)<\/p>/g)]
      .map(([, question, answer]) => [plainText(question), plainText(answer)]);
    assert.ok(visible.length > 0, path);
    assert.deepEqual(visible, faq.mainEntity.map(item => [item.name, item.acceptedAnswer.text]), path);
  }
});

test('writing index preserves publication dates and matches each updated article', () => {
  const index = read('../site/blog/index.html');
  const blog = graphFor(index).find(item => item['@type'] === 'Blog');
  for (const post of blog.blogPost) {
    const path = new URL(post.url).pathname;
    const page = read('../site' + path + 'index.html');
    const article = graphFor(page).find(item => item['@type'] === 'BlogPosting');
    assert.equal(article.headline, plainText(page.match(/<h1>(.*?)<\/h1>/)[1]));
    assert.ok(index.includes('href="' + path + '"'));
    assert.ok(plainText(index.split('<main>')[1]).includes(article.headline));
    for (const key of ['url', 'headline', 'datePublished', 'dateModified']) {
      assert.equal(post[key], article[key], path);
    }
    assert.ok(article.dateModified >= article.datePublished);
    assert.ok(page.includes('property="article:published_time" content="' + article.datePublished + '"'));
    assert.ok(page.includes('property="article:modified_time" content="' + article.dateModified + '"'));
  }
});

test('first-run copy describes explicit provider-aware model selection', () => {
  assert.doesNotMatch(html, /By default, transcription and analysis use the Gemini API/i);
  assert.doesNotMatch(html, /add a Gemini API key in Admin/i);
  assert.match(html, /agents start as Not selected/i);
  assert.match(html, /Recommended/i);
});

test('network failures keep the email valid and show an actionable retry', async () => {
  let submit;
  const emailAttributes = new Map();
  const button = { disabled: false };
  const status = { dataset: {}, textContent: '' };
  const email = {
    removeAttribute(name) { emailAttributes.delete(name); },
    setAttribute(name, value) { emailAttributes.set(name, value); },
  };
  const form = {
    addEventListener(_name, handler) { submit = handler; },
    querySelector() { return button; },
    removeAttribute() {},
    reportValidity() { return true; },
    reset() {},
    setAttribute() {},
  };
  const document = {
    getElementById(id) {
      return { 'interest-form': form, 'interest-email': email, 'interest-status': status }[id];
    },
  };
  class FakeFormData {
    get(name) {
      return name === 'email' ? 'person@example.com' : 'turnstile-token';
    }
  }

  vm.runInNewContext(interestScript, {
    document,
    fetch: async () => { throw new TypeError('Failed to fetch'); },
    FormData: FakeFormData,
    window: { turnstile: { reset() {} } },
  });
  submit({ preventDefault() {} });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(status.textContent, "We couldn't save this right now. Please try again.");
  assert.equal(emailAttributes.has('aria-invalid'), false);
  assert.equal(button.disabled, false);
});

test('customer guidance never uses GitHub as the executable access boundary', () => {
  const forbidden = [
    /github\.com\/[^\s"'<>)]*\/releases\/download\//i,
    /private GitHub repository/i,
    /(?:assets|bundles|executables)[^.\n]{0,100}attach(?:ed|es)?[^.\n]{0,100}GitHub release/i,
    /downloads?[^.\n]{0,120}(?:GitHub (?:login|account|membership)|authenticated GitHub access)/i,
    /(?:GitHub (?:login|account|membership)|authenticated GitHub access)[^.\n]{0,120}(?:downloads?|install)/i,
  ];
  for (const [path, content] of customerContent) {
    for (const pattern of forbidden) assert.doesNotMatch(content, pattern, path);
  }
});

test('customer download entry points use the authenticated Backchannel portal', () => {
  for (const path of [
    '../README.md',
    '../docs/quickstart.md',
    '../site/index.html',
    '../site/private-meeting-ai/index.html',
    '../site/analyst-lenses/index.html',
    '../site/fireflies-alternative/index.html',
    '../site/granola-alternative/index.html',
    '../site/otter-alternative/index.html',
    '../site/vs-meetily/index.html',
    '../site/open-source-meeting-assistants/index.html',
    '../site/vs-anarlog/index.html',
    '../site/fathom-alternative/index.html',
    '../site/read-ai-alternative/index.html',
    '../site/gong-and-backchannel/index.html',
    '../site/vs-clari-copilot/index.html',
    '../site/teams-premium-alternative/index.html',
    '../site/plaud-alternative/index.html',
    '../site/llms.txt',
  ]) assert.match(read(path), new RegExp(portal.replaceAll('.', '\\.'), 'i'), path);
});

test('historical release pages deep-link only their own entitled version', () => {
  const releasePaths = new Set();
  for (const version of ['v0.1.0', 'v0.1.1', 'v0.2.0', 'v0.2.1', 'v0.2.2', 'v0.2.3', 'v0.2.4', 'v0.2.5']) {
    const path = `../site/releases/${version}/index.html`;
    releasePaths.add(path);
    const content = read(path);
    assert.match(content, new RegExp(`${portal.replaceAll('.', '\\.')}\\?version=${version}`, 'i'), path);
    for (const other of ['v0.1.0', 'v0.1.1', 'v0.2.0', 'v0.2.1', 'v0.2.2', 'v0.2.3', 'v0.2.4', 'v0.2.5']) {
      if (other !== version) assert.doesNotMatch(content, new RegExp(`downloads\\.backchannel\\.page/\\?version=${other}`, 'i'), path);
    }
  }
  for (const [path, content] of customerContent) {
    if (!releasePaths.has(path)) assert.doesNotMatch(content, /downloads\.backchannel\.page\/\?version=/i, path);
  }
});

test('public GitHub source, issue, license, star, and release-note links remain', () => {
  const content = customerContent.map(([, value]) => value).join('\n');
  assert.match(content, /https:\/\/github\.com\/talberthoule\/backchannel(?:\.git)?["')\s]/i);
  assert.match(content, /https:\/\/github\.com\/talberthoule\/backchannel\/issues/i);
  assert.match(content, /https:\/\/github\.com\/talberthoule\/backchannel\/blob\/master\/LICENSE/i);
  assert.match(read('../site/index.html'), /href="https:\/\/github\.com\/talberthoule\/backchannel"[^>]*>Star on GitHub/i);
  for (const version of ['v0.1.0', 'v0.1.1', 'v0.2.0', 'v0.2.1', 'v0.2.2', 'v0.2.3', 'v0.2.4', 'v0.2.5']) {
    assert.match(content, new RegExp(`https://github\\.com/talberthoule/backchannel/releases/tag/${version}`));
  }
});

// Adding a page to this site is never one file: it also has to reach the
// sitewide footer, the sitemap, and llms.txt. Walking the directory rather
// than listing paths means a page added later is held to the same rule.
function everySitePage() {
  const root = new URL('../site/', import.meta.url);
  const found = [];
  const walk = (dir) => {
    for (const entry of readdirSync(dir)) {
      const child = new URL(`${entry}${statSync(new URL(entry, dir)).isDirectory() ? '/' : ''}`, dir);
      if (child.href.endsWith('/')) walk(child);
      else if (entry === 'index.html') found.push(child);
    }
  };
  walk(root);
  return found;
}

test('the privacy deep-dive is reachable from every page that carries the footer', () => {
  const target = '/private-meeting-ai/';
  const orphans = [];
  let carriers = 0;
  for (const page of everySitePage()) {
    const content = readFileSync(page, 'utf8');
    if (!content.includes('footer-compare')) continue;
    carriers += 1;
    if (!content.includes(`href="${target}"`)) orphans.push(page.pathname);
  }
  assert.ok(carriers > 20, `expected the footer on most pages, saw ${carriers}`);
  assert.deepEqual(orphans, [], 'pages carrying the footer but not linking the privacy page');
});

test('the privacy deep-dive is indexed for crawlers and for agents', () => {
  assert.match(read('../site/sitemap.xml'), /<loc>https:\/\/backchannel\.page\/private-meeting-ai\/<\/loc>/);
  assert.match(read('../site/llms.txt'), /https:\/\/backchannel\.page\/private-meeting-ai\//);
  assert.match(read('../site/private-meeting-ai/index.html'), /rel="canonical" href="https:\/\/backchannel\.page\/private-meeting-ai\/"/);
});

test('the analyst lenses walkthrough is linked, indexed, and ships both themes of every shot', () => {
  const page = read('../site/analyst-lenses/index.html');
  assert.match(read('../site/sitemap.xml'), /<loc>https:\/\/backchannel\.page\/analyst-lenses\/<\/loc>/);
  assert.match(read('../site/llms.txt'), /https:\/\/backchannel\.page\/analyst-lenses\//);
  assert.match(page, /rel="canonical" href="https:\/\/backchannel\.page\/analyst-lenses\/"/);
  const agents = html.split('<section id="agents"')[1].split('</section>')[0];
  assert.match(agents, /href="\/analyst-lenses\/"/);
  assert.match(page, /<script src="\/analyst-lenses\/walkthrough\.js" defer><\/script>/);
  statSync(new URL('../site/analyst-lenses/walkthrough.js', import.meta.url));
  // The walkthrough styles live beside the page, not in style.css, which sits
  // at the structural gate's 3000-line limit (sentrux max_file_lines).
  assert.match(page, /<link rel="stylesheet" href="\/analyst-lenses\/walkthrough\.css" \/>/);
  statSync(new URL('../site/analyst-lenses/walkthrough.css', import.meta.url));
  assert.doesNotMatch(read('../site/style.css'), /\.lw-/);

  // Every screenshot the page references exists, and each has its other-theme twin.
  const shots = new Set([...page.matchAll(/\/assets\/lenses\/([a-z-]+?)(?:-dark)?\.webp/g)].map((m) => m[1]));
  assert.ok(shots.size >= 4, `expected the page to show its captures, saw ${shots.size}`);
  for (const stem of shots) {
    for (const file of [`${stem}.webp`, `${stem}-dark.webp`]) {
      statSync(new URL(`../site/assets/lenses/${file}`, import.meta.url));
    }
  }

  // The lenses are prompt sections of one call with a fixed reply shape; the
  // page must not describe them otherwise.
  assert.doesNotMatch(page, /dynamic schema|agent-like/i);
  assert.match(page, /Step 1 sketches the design Backchannel avoids, so its three findings are examples/);
});

test('the sitemap remains a same-host index while public pages link to the portal', () => {
  const sitemap = read('../site/sitemap.xml');
  const locations = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map((match) => match[1]);
  assert.ok(locations.length > 0);
  assert.ok(locations.every((location) => location.startsWith('https://backchannel.page/')));
  assert.doesNotMatch(sitemap, /downloads\.backchannel\.page/i);
  assert.match(read('../site/index.html'), /https:\/\/downloads\.backchannel\.page\//i);
});

test('historical migration normalizes peeled commit timestamps to strict UTC', () => {
  const releasing = read('../docs/releasing.md');
  assert.match(releasing, /\[DateTimeOffset\]::Parse/);
  assert.match(releasing, /\.UtcDateTime\.ToString\("yyyy-MM-dd'T'HH:mm:ss'Z'"/);
  for (const version of ['v0.1.0', 'v0.1.1', 'v0.2.0', 'v0.2.1']) {
    assert.match(releasing, new RegExp(`git rev-parse ['"]${version}\\^\\{commit\\}['"]`));
  }
  assert.doesNotMatch(releasing, /\$v\d+Time\s*=\s*\(& git show[^\n]+\)\.Trim\(\)/);
});

test('production deployment always rebuilds immediately before Wrangler deploy', () => {
  const deployment = read('../docs/deployment.md');
  assert.match(deployment, /^npm run deploy$/m);
  assert.doesNotMatch(deployment, /^npx wrangler deploy$/m);
  assert.match(deployment, /never deploy (?:a )?preexisting `dist-site`|fresh build immediately before deploy/i);
});

test('rollout order deploys the held branch before catalog, benchmark, acceptance, and cutover', () => {
  const deployment = read('../docs/deployment.md');
  const hold = '57fc8d991b8101a2db5889df16ce5a26078baff2';
  const steps = [
    'Merge the control-plane branch',
    `git merge-base --is-ancestor ${hold} origin/master`,
    'Seed and migrate the release catalog',
    'Benchmark the real password work factor',
    'Accept accounts and downloads',
    `git revert ${hold}`,
  ].map((step) => deployment.indexOf(step));
  assert.ok(steps.every((position) => position >= 0));
  assert.deepEqual(steps, [...steps].sort((left, right) => left - right));
  assert.match(deployment, /available.*true/i);
  assert.match(deployment, /Migrate `v0\.1\.0` once as the seed/i);
  assert.match(deployment, /Do not migrate the\s+seed version again/i);
});

test('staged link cutover names the exact mechanically revertible hold', () => {
  const hold = '57fc8d991b8101a2db5889df16ce5a26078baff2';
  for (const path of ['../docs/deployment.md', '../docs/releasing.md']) {
    const runbook = read(path);
    assert.match(runbook, new RegExp(hold));
    assert.match(runbook, new RegExp(`git revert ${hold}`));
    assert.match(runbook, new RegExp(`git merge-base --is-ancestor ${hold} origin/master`));
    assert.match(runbook, /Do not squash or rebase/i);
    assert.ok([...runbook.matchAll(/git revert ([0-9a-f]{40})/g)]
      .every((match) => match[1] === hold));
  }
  const releasing = read('../docs/releasing.md');
  assert.match(releasing, /Follow \[Deployment\]\(deployment\.md\).*ordered gate/is);
});

test('D1 exports require operator-supplied absolute paths outside the repository', () => {
  const deployment = read('../docs/deployment.md');
  assert.match(deployment, /BACKCHANNEL_D1_BACKUP_PATH/);
  assert.match(deployment, /\[IO\.Path\]::IsPathRooted\(/);
  assert.match(deployment, /--output="\$backupPath"/);
  assert.doesNotMatch(deployment, /--output=(?:backchannel-interest-backup|interest-subscribers)\.sql/);
});

test('progressive release recovery names the platform boundary precisely', () => {
  const releasing = read('../docs/releasing.md');
  assert.match(releasing, /failure before one platform's manifest is created leaves that platform\s+hidden/i);
  assert.match(releasing, /Latest may name the progressive\s+release as soon as its first platform is complete/i);
  assert.match(releasing, /GitHub note creation fails after Latest advances/i);
  assert.doesNotMatch(releasing, /point Latest at a partial release/i);
});

test('release, download and signing pages disclose the current signing status', () => {
  for (const page of [html, read('../site/releases/index.html'), read('../site/downloads/index.html'),
                      read('../site/releases/v0.8.0/index.html')]) {
    assert.ok(page.includes('/code-signing/">Code signing policy</a>'));
    assert.ok(page.includes('/privacy/">Privacy policy</a>'));
  }
  const policy = read('../site/code-signing/index.html');
  assert.ok(policy.includes('unsigned Windows'));
  assert.ok(policy.includes('Ed25519'));
  assert.ok(read('../site/privacy/index.html').includes('Gemini Files'));
});
