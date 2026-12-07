const grid = document.getElementById("grid");
const meta = document.getElementById("meta");
const form = document.getElementById("search-form");
const input = document.getElementById("search-input");
const button = document.getElementById("search-button");
const libraryCount = document.getElementById("library-count");
const examples = document.getElementById("examples");

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

function cardHtml(photo, showScore) {
  const score = showScore && typeof photo.score === "number"
    ? `<p class="score">相似度 ${photo.score.toFixed(2)}</p>`
    : "";
  const place = photo.place
    ? ` <span class="place">${escapeHtml(photo.place)}</span>`
    : "";
  const caption = photo.caption
    ? `<p class="caption">${escapeHtml(photo.caption)}</p>`
    : "";
  return `
    <a class="card" href="${escapeHtml(photo.url)}" target="_blank" rel="noopener">
      <div class="thumb"><img src="${escapeHtml(photo.url)}" alt="" loading="lazy"></div>
      <div class="info">
        <p class="date">${escapeHtml(photo.date.replaceAll("-", "."))}${place}</p>
        ${caption}
        ${score}
      </div>
    </a>`;
}

function renderPhotos(photos, showScore) {
  if (!photos.length) {
    grid.innerHTML = '<p class="empty">没有找到符合条件的照片。</p>';
    return;
  }
  grid.innerHTML = photos.map((photo) => cardHtml(photo, showScore)).join("");
}

function setBusy(busy) {
  button.disabled = busy;
  button.textContent = busy ? "匹配中…" : "搜索";
}

function describeResult(data) {
  const parts = [`找到 <strong>${data.total}</strong> 张`];
  if (data.time_filter) {
    parts.push(`时间：<strong>${escapeHtml(data.time_filter.label)}</strong>`);
  }
  if (data.semantic_query) {
    parts.push(`语义：<strong>${escapeHtml(data.semantic_query)}</strong>`);
  }
  return parts.join(" · ");
}

async function search(query) {
  setBusy(true);
  meta.textContent = "正在理解这句话并匹配照片…";
  try {
    const response = await fetch("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query }),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || "搜索失败");
    }
    const data = await response.json();
    meta.innerHTML = data.total
      ? describeResult(data)
      : describeResult(data) + " · 该时间范围内没有匹配的照片";
    renderPhotos(data.results, true);
    libraryCount.textContent = "";
  } catch (error) {
    meta.textContent = `搜索失败：${error.message}`;
    renderPhotos([], false);
  } finally {
    setBusy(false);
  }
}

async function loadLibrary() {
  try {
    const response = await fetch("/api/library");
    if (!response.ok) throw new Error("照片库不可用");
    const data = await response.json();
    libraryCount.textContent = `${data.total} 张照片`;
    meta.innerHTML = `共 <strong>${data.total}</strong> 张本地照片 · 按拍摄时间排列`;
    renderPhotos(data.photos, false);
  } catch (error) {
    meta.textContent = "照片库加载失败，请确认服务已启动。";
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const query = input.value.trim();
  if (query) search(query);
});

examples.addEventListener("click", (event) => {
  const target = event.target.closest("button[data-query]");
  if (!target) return;
  input.value = target.dataset.query;
  search(target.dataset.query);
});

loadLibrary();
