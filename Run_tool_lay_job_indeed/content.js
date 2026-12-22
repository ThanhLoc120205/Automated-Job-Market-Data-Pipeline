// content.js (hiển thị maxPages trong giao diện và cho phép chỉnh sửa)

let isCrawling = false;
let currentPage = 1;
let allJobs = [];
let maxPages = 5; // crawl tối đa 5 trang
let hasExported = false;
let resumeFromIndex = 0; // index of the card to resume from after a 404 recovery
let filterKeywords = []; // comma-separated keywords to auto-remove jobs by title
let filterLocations = []; // comma-separated locations to keep (location-only mode)

function wait(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

function randomWait(minMs = 1500, maxMs = 3500) {
  const delay = Math.floor(Math.random() * (maxMs - minMs + 1)) + minMs;
  return wait(delay);
}

// Try multiple CSS selectors in order and return the first matching element
function queryFirst(root, selectors) {
  if (!root) return null;
  for (const sel of selectors) {
    try {
      const el = root.querySelector(sel);
      if (el) return el;
    } catch {
      // Ignore invalid selector in older browsers
    }
  }
  return null;
}

// Extract cleaned text from the first matching selector in the fallback list
function extractTextWithFallbacks(root, selectors, fallbackValue = "N/A") {
  if (!root) return fallbackValue;
  for (const sel of selectors) {
    try {
      const el = root.querySelector(sel);
      const text = el?.innerText?.trim() || el?.textContent?.trim();
      if (text) return text;
    } catch {
      // Ignore invalid selector
    }
  }
  return fallbackValue;
}

function log(...args) {
  console.log("[Indeed Crawler]", ...args);
}

// Extract the stable Indeed job key (jk parameter) from a job URL.
// This is the unique identifier for each job on Indeed, unlike the full URL
// which contains tracking params (bb, xkcb, etc.) that change every visit.
function extractJobKey(url) {
  if (!url) return null;
  try {
    const match = url.match(/[?&]jk=([a-f0-9]+)/i)
      || url.match(/\/viewjob\?jk=([a-f0-9]+)/i)
      || url.match(/\/rc\/clk\?jk=([a-f0-9]+)/i);
    return match ? match[1] : null;
  } catch {
    return null;
  }
}

// Check whether a text string looks like an actual salary value.
// A valid salary must contain BOTH:
//   1. A currency indicator — either a symbol ($, €, £, ¥, ₹, ₩, ₫, ₺, ₽, ₴, ฿, RM, R$, kr, zł)
//      or a 3-letter ISO currency code (USD, EUR, GBP, etc.)
//   2. At least one digit
// Examples that PASS:  "$80,000–$105,000 a year", "€3,000/month", "$47.60 an hour",
//                      "50,000 USD", "¥500,000", "₹8,00,000 per annum"
// Examples that FAIL:  "Full-time", "Contract", "Part-time", "Temporary"
function looksLikeSalary(text) {
  if (!text) return false;

  const hasDigit = /\d/.test(text);
  if (!hasDigit) return false;

  // Common currency symbols (covers ~95% of world currencies)
  const currencySymbolPattern = /[$€£¥₹₩₫₺₽₴฿]/;
  // Multi-character currency prefixes/suffixes (e.g. RM for Malaysian Ringgit,
  // R$ for Brazilian Real, kr for Scandinavian Krone, zł for Polish Złoty)
  const multiCharCurrencyPattern = /\b(RM|R\$|kr|zł|Rp|Rs|CHF)\b/i;
  // Explicit whitelist of real ISO 4217 currency codes (avoid matching INC, CCQ, MRC, LES, etc.)
  const isoCurrencyPattern = /\b(CAD|USD|EUR|GBP|AUD|NZD|JPY|CNY|CHF|INR|SGD|HKD|VND|MXN|BRL|SEK|NOK|DKK|PLN|KRW|THB|MYR|IDR|PHP)\b/;

  if (currencySymbolPattern.test(text)) return true;
  if (multiCharCurrencyPattern.test(text)) return true;
  if (isoCurrencyPattern.test(text)) return true;

  return false;
}


const DESC_SELECTORS = [
  '#jobDescriptionText',
  '[data-testid="jobsearch-JobComponent-description"]',
  '.simple-job-description',
  '[class*="simple-job-description"]',
  '.react-native-html-content',
  '.jobsearch-jobDescriptionText',
  '[id*="jobDescription"]',
  '[class*="jobDescriptionText"]'
];

// Resolve the active detail container (supports inline DOM, React Native ViewJob, and same-origin iframe)
function getDetailSearchRoot() {
  const iframeSelectors = [
    '#vjs-container-iframe',
    'iframe[id*="vjs"]',
    'iframe[title*="job" i]',
    '#jobsearch-ViewjobPaneWrapper iframe'
  ];
  for (const sel of iframeSelectors) {
    const iframe = document.querySelector(sel);
    if (iframe) {
      try {
        const doc = iframe.contentDocument || iframe.contentWindow?.document;
        if (doc && doc.body && doc.body.innerText.trim().length > 0) {
          return doc;
        }
      } catch {
        // Cross-origin iframe; fall back to main document
      }
    }
  }

  const panelContainers = [
    '#jobsearch-ViewjobPaneWrapper',
    '#viewJobSSRRoot',
    '.jobsearch-ViewJobLayout',
    '.jobsearch-RightPane',
    '#job_details_container',
    '[class*="ViewjobPaneWrapper"]',
    '#jobDetailsSection'
  ];
  const matchedPanel = queryFirst(document, panelContainers);
  if (matchedPanel) return matchedPanel;

  // React Native ViewJob (rnvj-component) fallback: walk up from description heading/body
  const vjAnchor = queryFirst(document, [
    '[data-testid="vj-job-description-heading"]',
    '.simple-job-description',
    '.react-native-html-content'
  ]);
  if (vjAnchor) {
    let node = vjAnchor;
    for (let depth = 0; depth < 6 && node.parentElement; depth++) {
      const parent = node.parentElement;
      if (parent === document.body || parent.tagName === 'MAIN' || parent.id === 'mosaic-jobResults') {
        break;
      }
      node = parent;
    }
    return node;
  }

  return document;
}

// Wait until the side detail panel populates (or changes from previous job description)
async function waitForDetailPanel(previousDesc = '', timeoutMs = 4500) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const root = getDetailSearchRoot();
    const descEl = queryFirst(root, DESC_SELECTORS);
    const currentDesc = (descEl?.innerText || descEl?.textContent || '').replace(/\s+/g, ' ').trim();
    if (currentDesc && currentDesc !== previousDesc) {
      return root;
    }
    await wait(250);
  }
  return getDetailSearchRoot();
}

function isInsideDescriptionBody(el) {
  return Boolean(el.closest('.react-native-html-content, .simple-job-description, #jobDescriptionText, [data-testid="jobsearch-JobComponent-description"], button'));
}

// Extract Job Type (Full-time, Part-time, Contract, Internship, etc.)
function extractJobType(searchRoot, card) {
  const jobTypePatterns = [
    /\b(full[- ]?time|part[- ]?time|contract|temporary|permanent|internship|intern|co-?op|casual|seasonal|freelance|apprenticeship)\b/gi,
    /\b(temps plein|temps partiel|contrat|temporaire|permanent|stage)\b/gi
  ];
  const selectors = [
    '#salaryInfoAndJobType span',
    '#salaryInfoAndJobType div',
    '[data-testid="salaryInfoAndJobType"] span',
    '[data-testid="jobsearch-JobInfoHeader-jobType"]',
    '[data-testid*="jobType" i]',
    '[aria-label*="Job type" i]',
    '[data-testid="jobDetailsSection"] div',
    '[id*="jobDetails"] div',
    '[data-testid="attribute_snippet_testid"]',
    '.jobsearch-JobMetadataHeader-item',
    '[class*="metadata"] li',
    '[class*="metadata"] div'
  ];

  const found = new Set();
  const collectFromRoot = (root, allowGenericScan = false) => {
    if (!root) return;
    const scanList = allowGenericScan && root !== document
      ? [...selectors, 'div', 'span', 'li']
      : selectors;

    for (const sel of scanList) {
      root.querySelectorAll(sel).forEach(el => {
        if (isInsideDescriptionBody(el)) return;
        const raw = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
        if (!raw || raw.length > 80) return;
        for (const pattern of jobTypePatterns) {
          for (const match of raw.matchAll(pattern)) {
            found.add(match[0].replace(/\s+/g, ' ').trim());
          }
        }
      });
      if (found.size > 0 && sel === 'div') break;
    }
  };

  collectFromRoot(searchRoot, true);
  if (found.size === 0 && card) collectFromRoot(card, true);

  return found.size > 0 ? Array.from(found).join(', ') : 'N/A';
}

// Extract Posted Date (e.g. "Posted 3 days ago", "Today", "30+ days ago")
function extractPostedDate(card, searchRoot) {
  const dateSelectors = [
    '[data-testid="myJobsStateDate"]',
    'span.date',
    '.date',
    '[class*="date"]',
    '[data-testid="jobsearch-JobMetadataFooter"] span',
    '.underShelfFooter span',
    '[class*="jobAge"]',
    '.result-footer span'
  ];
  const datePattern = /(just posted|today|posted\s+.*ago|\d+\+?\s*(?:day|days|hour|hours|month|months)\s*ago|active\s+\d+\s+days?\s+ago|aujourd'hui|publi[ée]e?.*|il y a\s+\d+\s+.*)/i;

  const inspectRoot = (root) => {
    if (!root) return null;
    for (const sel of dateSelectors) {
      const els = root.querySelectorAll(sel);
      for (const el of els) {
        const raw = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
        if (!raw || raw.length > 80) continue;
        const cleaned = raw.replace(/^Employer\s*/i, '').replace(/^Posted\s+/i, 'Posted ').trim();
        if (datePattern.test(cleaned)) {
          return cleaned;
        }
      }
    }
    // Fallback: inspect short lines in card text
    const fullText = root.innerText || '';
    for (const line of fullText.split('\n')) {
      const trimmed = line.replace(/\s+/g, ' ').trim();
      if (trimmed && trimmed.length <= 60 && datePattern.test(trimmed)) {
        return trimmed.replace(/^Employer\s*/i, '').trim();
      }
    }
    return null;
  };

  return inspectRoot(card) || inspectRoot(searchRoot) || 'N/A';
}

// Extract Job Description from the right-hand detail panel (capped for storage safety)
function extractJobDescription(searchRoot, maxLength = 4000) {
  const raw = extractTextWithFallbacks(searchRoot, DESC_SELECTORS, '');
  if (!raw) return 'N/A';
  const normalized = raw.replace(/\s+/g, ' ').trim();
  if (!normalized) return 'N/A';
  return normalized.length > maxLength ? normalized.slice(0, maxLength) + '...' : normalized;
}

// Extract Salary from side panel first, then fallback to job card snippets
function extractSalary(searchRoot, card) {
  const salarySelectors = [
    '#salaryInfoAndJobType span',
    '#salaryInfoAndJobType div',
    '[data-testid="salaryInfoAndJobType"] span',
    '[data-testid="jobsearch-SalarySection"] span',
    '[data-testid="jobsearch-JobInfoHeader-salary"]',
    '[data-testid*="salary" i]',
    '[data-testid="attribute_snippet_testid"]',
    '.salary-snippet-container',
    '[class*="salary-snippet"]',
    '[class*="metadata"] li',
    '[class*="metadata"] div',
    '.css-1cvvo1b'
  ];

  const scanRoot = (root, allowGenericScan = false) => {
    if (!root) return null;
    const scanList = allowGenericScan && root !== document
      ? [...salarySelectors, 'span', 'p', 'li', 'div']
      : salarySelectors;

    let bestMatch = null;
    for (const sel of scanList) {
      const els = root.querySelectorAll(sel);
      for (const el of els) {
        if (isInsideDescriptionBody(el)) continue;
        const text = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
        if (text && text.length <= 100 && looksLikeSalary(text)) {
          // Prefer the shortest/innermost string (avoid outer header wrapper containing company + rating)
          if (!bestMatch || text.length < bestMatch.length) {
            bestMatch = text;
          }
        }
      }
      if (bestMatch && !['span', 'p', 'li', 'div'].includes(sel)) {
        return bestMatch;
      }
    }
    return bestMatch;
  };

  return scanRoot(searchRoot, true) || scanRoot(card, true) || 'N/A';
}

// Check if a job is already in allJobs. Uses the jk key for accuracy;
// falls back to title+company+location if no key is available.
function isJobDuplicate(newJob) {
  const newKey = extractJobKey(newJob.link);
  return allJobs.some(existing => {
    // Primary: compare jk keys (most reliable)
    if (newKey) {
      const existingKey = extractJobKey(existing.link);
      if (existingKey && existingKey === newKey) return true;
    }
    // Fallback: compare title + company + location
    return existing.title === newJob.title
      && existing.company === newJob.company
      && existing.location === newJob.location;
  });
}

// Check if a job title matches any of the user's filter keywords.
// Returns true if the job should be REMOVED (i.e., title contains a keyword).
function shouldRemoveJob(jobTitle) {
  if (!filterKeywords.length || !jobTitle) return false;
  const lowerTitle = jobTitle.toLowerCase();
  return filterKeywords.some(kw => lowerTitle.includes(kw));
}

// Check if a job's location matches any of the user's allowed locations.
// Returns true if the job should be KEPT (i.e., location contains an allowed area).
// If no locations are specified, all jobs are kept.
function shouldKeepByLocation(jobLocation) {
  if (!filterLocations.length) return true; // no filter → keep all
  if (!jobLocation || jobLocation === "N/A") return false;
  const lowerLoc = jobLocation.toLowerCase();
  return filterLocations.some(loc => lowerLoc.includes(loc));
}

// Re-render the table from allJobs (used after filtering)
function rebuildTable() {
  const tbody = document.querySelector("#indeed-crawler-table tbody");
  if (!tbody) return;
  tbody.innerHTML = "";
  allJobs.forEach(job => appendToTable(job));
}

// Parse the keyword input string into a trimmed, lowercased array
function parseKeywords(input) {
  if (!input || !input.trim()) return [];
  return input.split(",")
    .map(kw => kw.trim().toLowerCase())
    .filter(kw => kw.length > 0);
}

function isPageNotFound() {
  const title = document.title.toLowerCase();
  const bodyText = (document.body?.innerText || '').toLowerCase().slice(0, 3000);
  const combined = title + ' ' + bodyText;

  // Multi-language "page not found" / 404 phrases for Indeed's international sites
  const notFoundPhrases = [
    // Universal
    '404',
    // English
    'page not found', 'not found', 'the page you requested cannot be found',
    'this page could not be found', "we can't find that page",
    // French (fr.indeed.com, ca.indeed.com)
    'page introuvable', 'page non trouvée', 'cette page est introuvable',
    // German (de.indeed.com, at.indeed.com, ch.indeed.com)
    'seite nicht gefunden', 'seite wurde nicht gefunden',
    // Spanish (es.indeed.com, mx.indeed.com, ar.indeed.com)
    'página no encontrada', 'no se encontró la página', 'no se ha encontrado la página',
    // Portuguese (br.indeed.com, pt.indeed.com)
    'página não encontrada', 'página não foi encontrada',
    // Italian (it.indeed.com)
    'pagina non trovata',
    // Dutch (nl.indeed.com, be.indeed.com)
    'pagina niet gevonden',
    // Japanese (jp.indeed.com)
    'ページが見つかりません', 'ページが見つかりませんでした',
    // Korean (kr.indeed.com)
    'ページ를 찾을 수 없습니다',
    // Chinese Simplified (cn.indeed.com)
    '页面未找到', '找不到页面', '未找到页面',
    // Chinese Traditional (hk.indeed.com, tw.indeed.com)
    '頁面未找到', '找不到頁面',
    // Arabic (sa.indeed.com, ae.indeed.com)
    'الصفحة غير موجودة', 'لم يتم العثور على الصفحة',
    // Hindi (in.indeed.com)
    'पेज नहीं मिला', 'पृष्ठ नहीं मिला',
    // Polish (pl.indeed.com)
    'nie znaleziono strony', 'strona nie została znaleziona',
    // Swedish (se.indeed.com)
    'sidan hittades inte',
    // Norwegian (no.indeed.com)
    'siden ble ikke funnet',
    // Danish (dk.indeed.com)
    'siden blev ikke fundet',
    // Finnish (fi.indeed.com)
    'sivua ei löytynyt', 'sivua ei löydy',
    // Czech (cz.indeed.com)
    'stránka nenalezena', 'stránka nebyla nalezena',
    // Hungarian (hu.indeed.com)
    'az oldal nem található',
    // Romanian (ro.indeed.com)
    'pagina nu a fost găsită',
    // Turkish (tr.indeed.com)
    'sayfa bulunamadı',
    // Indonesian (id.indeed.com)
    'halaman tidak ditemukan',
    // Thai (th.indeed.com)
    'ไม่พบหน้าเว็บ', 'ไม่พบหน้า',
    // Vietnamese (vn.indeed.com)
    'không tìm thấy trang', 'trang không tồn tại',
    // Russian (ru.indeed.com)
    'страница не найдена',
    // Ukrainian (ua.indeed.com)
    'сторінку không знайдеno',
  ];

  // Check if any known 404 phrase appears in the title or body
  for (const phrase of notFoundPhrases) {
    if (combined.includes(phrase)) {
      return true;
    }
  }

  // Indeed-specific: check for error page DOM elements
  if (document.querySelector('.jobsearch-ErrorPage, .errorMessage, [data-testid="error-page"]')) {
    return true;
  }
  return false;
}

function createPanel() {
  if (document.querySelector("#indeed-crawler-panel")) return;

  const panel = document.createElement("div");
  panel.id = "indeed-crawler-panel";
  panel.innerHTML = `
    <div id="indeed-crawler-controls">
      <button id="indeed-start-btn">Bắt Đầu Thu Thập</button>
      <button id="indeed-stop-btn" disabled>Dừng Thu Thập</button>
      <button id="indeed-reset-btn">Xóa Dữ Liệu</button>
      <button id="indeed-csv-btn" disabled>Tải CSV</button>
      <label style="margin-left: 10px;">
        Số trang tối đa:
        <input type="number" id="max-pages-input" value="${maxPages}" min="1" style="width: 50px;"/>
      </label>
    </div>
    <div id="indeed-crawler-filter">
      <label>
        Loại bỏ jobs chứa từ khóa (cách nhau bằng dấu phẩy):
      </label>
      <div style="display: flex; gap: 6px; align-items: center;">
        <input type="text" id="filter-keywords-input" placeholder="vd: intern, senior, manager" value="${filterKeywords.join(', ')}" />
        <button id="indeed-filter-btn">Lọc</button>
      </div>
    </div>
    <div id="indeed-crawler-location-filter">
      <label>
        Chỉ giữ jobs ở khu vực (cách nhau bằng dấu phẩy):
      </label>
      <div style="display: flex; gap: 6px; align-items: center;">
        <input type="text" id="filter-locations-input" placeholder="vd: Remote, Houston, TX, New York" value="${filterLocations.join(', ')}" />
        <button id="indeed-location-filter-btn">Lọc Khu Vực</button>
      </div>
    </div>
    <div id="indeed-crawler-status">Chưa bắt đầu.</div>
    <div id="indeed-crawler-table-wrapper">
      <table id="indeed-crawler-table">
        <thead>
          <tr>
            <th>Company</th><th>Job Title</th><th>Link</th><th>Salary</th><th>Location</th><th>Apply Method</th><th>Job Type</th><th>Posted</th><th>Page</th>
          </tr>
        </thead>
        <tbody></tbody>
      </table>
    </div>
  `;
  document.body.appendChild(panel);

  document.getElementById("indeed-start-btn").onclick = () => {
    const inputVal = parseInt(document.getElementById("max-pages-input").value);
    if (!isNaN(inputVal) && inputVal > 0) {
      maxPages = inputVal;
      chrome.storage.local.set({ maxPages });
    }
    startCrawl();
  };

  document.getElementById("indeed-stop-btn").onclick = () => {
    if (isCrawling) {
      isCrawling = false;
      chrome.storage.local.set({ isCrawling: false, allJobs, pendingJob: null });
      updateStatus("Đã dừng thu thập.");
      updateButtonStates();
    }
  };

  document.getElementById("indeed-reset-btn").onclick = () => {
    chrome.storage.local.clear();
    allJobs = [];
    currentPage = 1;
    isCrawling = false;
    hasExported = false;
    document.querySelector("#indeed-crawler-table tbody").innerHTML = "";
    updateStatus("Đã xóa dữ liệu.");
    updateButtonStates();
  };

  document.getElementById("indeed-csv-btn").onclick = () => {
    if (!isCrawling && allJobs.length > 0) {
      exportCSV();
    }
  };

  // Filter button: parse keywords, remove matching jobs, and re-render
  document.getElementById("indeed-filter-btn").onclick = () => {
    const input = document.getElementById("filter-keywords-input").value;
    filterKeywords = parseKeywords(input);
    chrome.storage.local.set({ filterKeywords: input });

    if (filterKeywords.length === 0) {
      updateStatus("Không có từ khóa lọc. Dữ liệu giữ nguyên.");
      return;
    }

    const before = allJobs.length;
    allJobs = allJobs.filter(job => !shouldRemoveJob(job.title));
    const removed = before - allJobs.length;
    chrome.storage.local.set({ allJobs });
    rebuildTable();
    updateStatus(`Đã loại bỏ ${removed} job(s) chứa từ khóa: ${filterKeywords.join(", ")}. Còn lại ${allJobs.length} jobs.`);
    updateButtonStates();
  };

  // Location filter button: keep only jobs in specified locations, and re-render
  document.getElementById("indeed-location-filter-btn").onclick = () => {
    const input = document.getElementById("filter-locations-input").value;
    filterLocations = parseKeywords(input);
    chrome.storage.local.set({ filterLocations: input });

    if (filterLocations.length === 0) {
      updateStatus("Không có khu vực lọc. Dữ liệu giữ nguyên.");
      return;
    }

    const before = allJobs.length;
    allJobs = allJobs.filter(job => shouldKeepByLocation(job.location));
    const removed = before - allJobs.length;
    chrome.storage.local.set({ allJobs });
    rebuildTable();
    updateStatus(`Đã loại bỏ ${removed} job(s) ngoài khu vực: ${filterLocations.join(", ")}. Còn lại ${allJobs.length} jobs.`);
    updateButtonStates();
  };
}

function updateButtonStates() {
  const startBtn = document.getElementById("indeed-start-btn");
  const stopBtn = document.getElementById("indeed-stop-btn");
  const csvBtn = document.getElementById("indeed-csv-btn");

  if (startBtn) startBtn.disabled = isCrawling;
  if (stopBtn) stopBtn.disabled = !isCrawling;
  if (csvBtn) csvBtn.disabled = isCrawling || allJobs.length === 0;
}

function updateStatus(text) {
  document.getElementById("indeed-crawler-status").textContent = text;
  log(text);
}

function appendToTable(job) {
  const row = document.createElement("tr");
  const cells = [
    job.company || "N/A",
    job.title || "N/A",
    null, // Link cell
    job.salary || "N/A",
    job.location || "N/A",
    job.applyMethod || "N/A",
    job.jobType || "N/A",
    job.postedDate || "N/A",
    job.page ?? ""
  ];

  cells.forEach((val, idx) => {
    const td = document.createElement("td");
    if (idx === 2) {
      const a = document.createElement("a");
      a.href = job.link || "#";
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = "Link";
      td.appendChild(a);
    } else {
      td.textContent = String(val);
    }
    row.appendChild(td);
  });

  document.querySelector("#indeed-crawler-table tbody").appendChild(row);
}

async function startCrawl() {
  if (isCrawling) return;
  isCrawling = true;
  hasExported = false;
  resumeFromIndex = 0;
  chrome.storage.local.set({ isCrawling, maxPages, resumeFromIndex: 0, pendingJob: null });
  updateButtonStates();
  updateStatus("Bắt đầu crawl...");
  await crawlLoop();
}

async function crawlLoop(startIndex = 0) {
  log("Crawl loop bắt đầu tại trang", currentPage, "từ card index", startIndex);
  const success = await crawlPage(startIndex);
  if (!success && isCrawling) {
    updateStatus("Chuyển trang, sẽ tiếp tục sau reload...");
  }
}

async function waitForJobCards(timeout = 15000) {
  const start = Date.now();
  return new Promise((resolve, reject) => {
    const interval = setInterval(() => {
      // CẬP NHẬT SELECTOR CARD DANH SÁCH MỚI CỦA INDEED ĐỂ KHÔNG BỊ BỎ SÓT CARD
      const cards = document.querySelectorAll("div.job_seen_beacon, [class*='job_seen_beacon'], .css-1ac2vff");
      if (cards.length > 0) {
        clearInterval(interval);
        log("Đã tìm thấy", cards.length, "job cards");
        resolve(cards);
      } else if (Date.now() - start > timeout) {
        clearInterval(interval);
        reject("Timeout đợi job card");
      }
    }, 500);
  });
}

async function crawlPage(startIndex = 0) {
  try {
    updateStatus(`Đang crawl trang ${currentPage}...`);
    const jobCards = await waitForJobCards();

    for (let i = startIndex; i < jobCards.length; i++) {
      if (!isCrawling) return false;

      const card = jobCards[i];
      card.scrollIntoView({ behavior: 'smooth' });
      await randomWait(800, 1600);

      // =========================================================================
      // SELECTOR VỚI CƠ CHẾ FALLBACK ĐA LỚP CHỐNG LỖI N/A KHI INDEED ĐỔI DOM
      // =========================================================================
      const titleSelectors = ["h2.jobTitle a", "a.jcs-JobTitle", "a[id^='job_']", "a[data-jk]", "h2.jobTitle span[title]"];
      const companySelectors = ['[data-testid="company-name"]', 'span.companyName', '[class*="companyName"]', '.css-1h7lukg', '.css-6590bc'];
      const locationSelectors = ['[data-testid="text-location"]', 'div.companyLocation', '[class*="companyLocation"]', '.css-1restno', '.css-u5v85q'];
      const linkSelectors = ["h2.jobTitle a", "a.jcs-JobTitle", "a[id^='job_']", "a[data-jk]"];

      const rawTitle = extractTextWithFallbacks(card, titleSelectors, "N/A");
      const titleLink = queryFirst(card, linkSelectors);

      const pendingJob = {
        title: rawTitle !== "N/A" ? rawTitle.replace(/\s*- job post\s*$/i, '') : "N/A",
        company: extractTextWithFallbacks(card, companySelectors, "N/A"),
        location: extractTextWithFallbacks(card, locationSelectors, "N/A"),
        salary: "N/A",
        applyMethod: "N/A",
        jobType: "N/A",
        postedDate: extractPostedDate(card, null),
        crawledAt: new Date().toISOString(),
        jobDescription: "N/A",
        link: titleLink?.href || location.href,
        page: currentPage
      };
      // =========================================================================

      // Save pending job + current index to storage BEFORE clicking the link.
      // If the click navigates to a 404, we can recover using this info.
      // Skip this card if the job was already collected (e.g. from a
      // previous 404 recovery that added the pending job to the list)
      if (isJobDuplicate(pendingJob)) {
        log(`Bỏ qua (đã thu thập): "${pendingJob.title}" tại ${pendingJob.company}`);
        updateStatus(`Bỏ qua (đã thu thập): ${pendingJob.title}`);
        continue;
      }

      // Auto-remove: skip jobs whose title matches any filter keyword
      if (shouldRemoveJob(pendingJob.title)) {
        log(`Bỏ qua (từ khóa lọc): "${pendingJob.title}"`);
        updateStatus(`Bỏ qua (từ khóa lọc): ${pendingJob.title}`);
        continue;
      }

      // Location-only: skip jobs not in specified locations
      if (!shouldKeepByLocation(pendingJob.location)) {
        log(`Bỏ qua (ngoài khu vực): "${pendingJob.title}" tại ${pendingJob.location}`);
        updateStatus(`Bỏ qua (ngoài khu vực): ${pendingJob.title} – ${pendingJob.location}`);
        continue;
      }

      chrome.storage.local.set({ pendingJob, resumeFromIndex: i + 1 });

      // Click the card to open the side detail panel (stays on the same page)
      // Then read salary, apply method, job type, posted date, and description
      let salary = extractSalary(null, card);
      let applyMethod = "N/A";
      let jobType = extractJobType(null, card);
      let postedDate = pendingJob.postedDate;
      let jobDescription = "N/A";

      if (titleLink) {
        try {
          const prevRoot = getDetailSearchRoot();
          const prevDescEl = queryFirst(prevRoot, DESC_SELECTORS);
          const prevDesc = (prevDescEl?.innerText || prevDescEl?.textContent || '').replace(/\s+/g, ' ').trim();

          // Click link inside same page; if target="_blank" is set, strip it temporarily so side panel opens
          const hadTargetBlank = titleLink.getAttribute('target') === '_blank';
          if (hadTargetBlank) titleLink.removeAttribute('target');
          titleLink.click();
          if (hadTargetBlank) titleLink.setAttribute('target', '_blank');

          await randomWait(1500, 2600);
          let searchRoot = await waitForDetailPanel(prevDesc, 4500);

          // Fallback: if description didn't appear/change, try clicking the card container directly
          if (extractJobDescription(searchRoot) === "N/A") {
            card.click();
            searchRoot = await waitForDetailPanel(prevDesc, 2500);
          }

          salary = extractSalary(searchRoot, card);
          jobType = extractJobType(searchRoot, card);
          if (postedDate === "N/A") {
            postedDate = extractPostedDate(card, searchRoot);
          }
          jobDescription = extractJobDescription(searchRoot);
          log(`Card "${pendingJob.title}": salary=${salary}, jobType=${jobType}, posted=${postedDate}, descLen=${jobDescription.length}`);

          // CẬP NHẬT SELECTOR TÌM NÚT ỨNG TUYỂN CHUẨN ĐỂ ĐỊNH VỊ PHƯƠNG THỨC ỨNG TUYỂN CHÍNH XÁC HƠN
          const applySelectors = [
            '.jobsearch-IndeedApplyButton-newDesign',
            '#indeedApplyButton',
            'button[id*="indeedApply"]',
            '[data-testid="indeed-apply-button"]',
            '[data-testid*="apply" i]',
            '.jobsearch-ApplyButton-buttonContainer a',
            '.jobsearch-ApplyButton-buttonContainer button',
            '.ia-IndeedApplyButton',
            'a.jobsearch-IndeedApplyButton-newDesign',
            'button.jobsearch-IndeedApplyButton-newDesign',
            'a[href*="apply"]',
            ...(searchRoot !== document ? ['button', 'a'] : [])
          ];

          const candidates = [];
          for (const sel of applySelectors) {
            searchRoot.querySelectorAll(sel).forEach(el => candidates.push(el));
          }

          // 3) Classify each candidate; prefer the most specific match
          for (const el of candidates) {
            const txt = (el.innerText || el.textContent || '').trim().toLowerCase();
            const isAnchor = el.tagName === 'A';
            const opensNewTab = el.getAttribute('target') === '_blank';
            const hasExternalRel = /noopener|noreferrer|external/.test(el.getAttribute('rel') || '');

            // ── "Apply on company site" indicators ──
            const companySitePhrases = [
              'company site', 'employer site', 'employer\'s site',
              'company website', 'employer website',
              // French
              'site de l\'entreprise', 'site de l\'employeur',
              // German
              'unternehmenswebsite', 'arbeitgeberseite',
              // Spanish
              'sitio de la empresa',
              // Portuguese
              'site da empresa',
              // Vietnamese
              'trang công ty', 'trang nhà tuyển dụng',
              // Japanese
              '企業サイト', '会社サイト',
            ];
            if (companySitePhrases.some(p => txt.includes(p))) {
              applyMethod = 'Apply on Company Site';
              break;
            }

            // ── "Apply now" / Easy Apply indicators ──
            const easyApplyPhrases = [
              'apply now', 'easily apply', 'easy apply', 'quick apply',
              // French
              'postuler maintenant', 'postuler facilement',
              // German
              'jetzt bewerben', 'schnell bewerben',
              // Spanish
              'solicitar ahora', 'postularse ahora',
              // Portuguese
              'candidatar-se agora',
              // Vietnamese
              'ứng tuyển ngay', 'ứng tuyển nhanh',
              // Japanese
              '今すぐ応募', '簡単応募',
            ];
            if (easyApplyPhrases.some(p => txt.includes(p))) {
              applyMethod = 'Apply Now';
              break;
            }

            // ── Heuristic: the word "apply" exists but no specific phrase ──
            if (txt.includes('apply') || txt.includes('postuler') || txt.includes('bewerben')
              || txt.includes('ứng tuyển') || txt.includes('応募')) {
              // Strong signal: <a target="_blank"> almost always means company site
              if (isAnchor && (opensNewTab || hasExternalRel)) {
                applyMethod = 'Apply on Company Site';
              } else if (isAnchor) {
                // Anchor without target="_blank" — check href for external domain
                const href = el.getAttribute('href') || '';
                const isExternal = href.startsWith('http') && !href.includes('indeed.com');
                applyMethod = isExternal ? 'Apply on Company Site' : 'Apply Now';
              } else {
                // <button> elements are typically Indeed's Easy Apply
                applyMethod = 'Apply Now';
              }
              break;
            }
          }

          // 4) Fallback: check the listing card itself for the "Easily apply" badge
          //    Indeed shows a small "Easily apply" / "ứng tuyển nhanh" tag on cards
          //    that support Easy Apply; its absence implies company-site apply.
          if (applyMethod === 'N/A') {
            const easyApplyBadge = card.querySelector(
              '.jobMetaDataGroup .ialbl, '           // "Easily apply" badge
              + 'span.iaLabel, '                       // Alternative badge class
              + '[data-testid="easyApply-badge"], '    // data-testid variant
              + '.indeed-apply-badge, '                // Generic badge
              + '.ialbl, '                             // Short class
              + '[class*="easyapply"]'                 // Hỗ trợ class động mới
            );
            if (easyApplyBadge) {
              applyMethod = 'Apply Now';
            } else {
              // No Easy Apply badge on the card → most likely company site
              applyMethod = 'Apply on Company Site';
            }
            log(`Apply method (từ badge fallback) cho "${pendingJob.title}": ${applyMethod}`);
          }
          log(`Apply method cho "${pendingJob.title}": ${applyMethod}`);
        } catch (e) {
          log("Không thể đọc salary/apply method từ side panel, bỏ qua:", e);
        }
      }

      const job = {
        ...pendingJob,
        salary,
        applyMethod,
        jobType,
        postedDate,
        jobDescription
      };

      allJobs.push(job);
      appendToTable(job);
      // Batch storage writes every 5 jobs to avoid O(N^2) serialization overhead
      if (allJobs.length % 5 === 0) {
        chrome.storage.local.set({ allJobs, pendingJob: null });
      } else {
        chrome.storage.local.set({ pendingJob: null });
      }
    }

    // Flush allJobs at end of page
    chrome.storage.local.set({ allJobs, pendingJob: null });

    // Reset resumeFromIndex after finishing all cards on this page
    resumeFromIndex = 0;
    chrome.storage.local.set({ resumeFromIndex: 0 });

    if (currentPage >= maxPages) {
      updateStatus("Đã đạt giới hạn số trang.");
      if (!hasExported) {
        exportCSV();
        hasExported = true;
      }
      isCrawling = false;
      chrome.storage.local.set({ isCrawling: false, allJobs, pendingJob: null });
      updateButtonStates();
      return false;
    }

    // CẬP NHẬT SELECTOR ĐỂ CHUYỂN TRANG THEO PHÂN TRANG MỚI CỦA INDEED
    const nextBtn = document.querySelector("a[aria-label='Next'], a[aria-label='Next Page'], a[data-testid='pagination-page-next'], [class*='Pagination'] a[aria-label*='Next']");

    if (nextBtn && !nextBtn.hasAttribute("aria-disabled")) {
      currentPage++;
      chrome.storage.local.set({ currentPage, allJobs, isCrawling, maxPages });
      nextBtn.scrollIntoView();
      await randomWait(1500, 3000);
      nextBtn.click();
      return false;
    } else {
      updateStatus("Hoàn tất crawl tất cả trang.");
      if (!hasExported) {
        exportCSV();
        hasExported = true;
      }
      isCrawling = false;
      chrome.storage.local.set({ isCrawling: false, allJobs, pendingJob: null });
      updateButtonStates();
      return false;
    }
  } catch (err) {
    console.error("Lỗi crawl page:", err);
    updateStatus("Lỗi crawl: " + err);
    return false;
  }
}

function exportCSV() {
  log("Bắt đầu xuất file CSV với", allJobs.length, "job");
  const headers = [
    "CompanyName",
    "Job Title",
    "Link",
    "Salary",
    "Location",
    "Apply Method",
    "Job Type",
    "Posted Date",
    "Crawled At",
    "Job Description",
    "Page"
  ];
  const rows = allJobs.map(j =>
    [
      j.company,
      j.title,
      j.link,
      j.salary,
      j.location,
      j.applyMethod,
      j.jobType || "N/A",
      j.postedDate || "N/A",
      j.crawledAt || "N/A",
      j.jobDescription || "N/A",
      j.page
    ].map(v => {
      const val = (typeof v === 'string' || typeof v === 'number') ? v.toString() : '';
      return `"${val.replace(/"/g, '""')}"`;
    }).join(",")
  );

  // Use \r\n line endings (RFC 4180 CSV standard — works on Windows, Mac, Linux)
  const csvContent = [headers.join(","), ...rows].join("\r\n");
  // Prepend UTF-8 BOM so Excel on all OSes correctly interprets Unicode characters
  const BOM = "\uFEFF";
  const blob = new Blob([BOM + csvContent], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);

  const jobCount = allJobs.length;
  // Sanitize filename: remove characters invalid on any OS
  // Windows forbids: \ / : * ? " < > |
  // Mac/Linux forbid: / and null byte
  // Also collapse multiple underscores and trim leading/trailing underscores
  const pageTitle = document.title
    .replace(/[\\/:*?"<>|\x00]/g, '_')  // Replace OS-invalid characters
    .replace(/[^\w\s-]/g, '_')           // Replace remaining non-alphanumeric
    .replace(/\s+/g, '_')                // Replace whitespace
    .replace(/_+/g, '_')                 // Collapse multiple underscores
    .replace(/^_+|_+$/g, '')             // Trim leading/trailing underscores
    .toLowerCase()
    .slice(0, 50);
  const filename = `${jobCount}_jobs_${pageTitle || 'indeed'}.csv`;

  chrome.runtime.sendMessage({ action: "saveToCSV", url, filename });
}

// --- Initialization: detect 404 first, then create panel & resume ---
function initialize() {
  // Always create the panel on Indeed pages
  createPanel();

  chrome.storage.local.get(["allJobs", "currentPage", "isCrawling", "maxPages", "pendingJob", "resumeFromIndex", "filterKeywords", "filterLocations"], data => {
    // Restore filter keywords first so they are available during crawl resume
    if (typeof data.filterKeywords === "string" && data.filterKeywords.trim()) {
      filterKeywords = parseKeywords(data.filterKeywords);
      const kwInput = document.getElementById("filter-keywords-input");
      if (kwInput) kwInput.value = data.filterKeywords;
    }

    // Restore location filter so it is available during crawl resume
    if (typeof data.filterLocations === "string" && data.filterLocations.trim()) {
      filterLocations = parseKeywords(data.filterLocations);
      const locInput = document.getElementById("filter-locations-input");
      if (locInput) locInput.value = data.filterLocations;
    }

    if (Array.isArray(data.allJobs)) {
      allJobs = data.allJobs;
      data.allJobs.forEach(appendToTable);
      updateStatus(`Khôi phục ${allJobs.length} công việc đã lưu.`);
    }
    if (typeof data.currentPage === "number") {
      currentPage = data.currentPage;
    }
    if (typeof data.maxPages === "number") {
      maxPages = data.maxPages;
      const input = document.getElementById("max-pages-input");
      if (input) input.value = maxPages;
    }
    if (typeof data.resumeFromIndex === "number") {
      resumeFromIndex = data.resumeFromIndex;
    }

    // If a "Page Not Found" is detected while crawling, handle the pending job
    if (isPageNotFound()) {
      if (data.isCrawling) {
        log("Phát hiện trang 404 trong khi đang crawl...");

        // Check if there's a pending job that caused this 404
        if (data.pendingJob) {
          const pending = data.pendingJob;

          if (isJobDuplicate(pending)) {
            // Job was already collected (e.g. from a previous crawl or
            // a prior 404 recovery) — do NOT add it again
            const existingKey = extractJobKey(pending.link);
            log(`Pending job đã có trong danh sách (jk=${existingKey}), bỏ qua:`, pending.title);
            updateStatus(`Bỏ qua (đã thu thập): ${pending.title} – đang quay lại...`);
          } else {
            // Add it to the list with salary & applyMethod = "N/A" since we
            // couldn't read the side panel before the 404
            log("Thêm pending job vào danh sách:", pending.title);
            allJobs.push(pending);
            appendToTable(pending);
            updateStatus(`Đã thêm: ${pending.title} (không lấy được salary/apply method) – đang quay lại...`);
          }

          // Save updated list and clear pendingJob
          chrome.storage.local.set({ allJobs, pendingJob: null });
        } else {
          updateStatus("Trang không tìm thấy – đang quay lại...");
        }

        // Go back to the search results; resumeFromIndex is already set
        // so the crawl will skip past the card that caused the 404
        setTimeout(() => {
          history.back();
        }, 1000);
      } else {
        updateStatus("Trang không tìm thấy (404).");
        updateButtonStates();
      }
      return;
    }

    // Normal page: resume crawling if needed
    if (data.isCrawling) {
      isCrawling = true;
      updateButtonStates();

      const startIdx = resumeFromIndex || 0;
      // Clear resume index since we're about to use it
      if (startIdx > 0) {
        log("Tiếp tục crawl từ card index", startIdx, "(sau phục hồi 404)");
      }

      waitForJobCards(15000).then(() => {
        crawlLoop(startIdx);
      }).catch(err => {
        console.warn("Không thể tiếp tục vì không tìm thấy job cards:", err);
        updateStatus("Không thể tiếp tục vì không tìm thấy job cards.");
        isCrawling = false;
        chrome.storage.local.set({ isCrawling: false, allJobs, pendingJob: null });
        updateButtonStates();
      });
    } else {
      updateButtonStates();
    }
  });
}

initialize();