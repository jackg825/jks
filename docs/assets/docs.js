/* jks Documentation Progressive Enhancements
 * - Two-state dark mode override (reverts to system, syncs across tabs)
 * - Scroll progress fallback when CSS scroll-driven animations are unsupported
 * - Native <dialog> lightbox zoom for figures/diagrams
 * - Copy-to-clipboard buttons on code blocks with centralized polite live region
 * - Sidebar TOC active section tracking via IntersectionObserver
 */
(() => {
  const isZh = document.documentElement.lang.toLowerCase().startsWith("zh");
  const meta = document.querySelector('meta[name="color-scheme"]');

  // Centralized polite live announcer
  const announcer = document.createElement("div");
  announcer.className = "visually-hidden";
  announcer.setAttribute("aria-live", "polite");
  announcer.setAttribute("aria-atomic", "true");
  document.body.appendChild(announcer);
  let announceTimer = 0;
  function announce(msg) {
    clearTimeout(announceTimer);
    announcer.textContent = "";
    announceTimer = setTimeout(() => { announcer.textContent = msg; }, 40);
  }

  // 1. Two-state theme toggle (follows modern-web-guidance/dark-mode-toggle)
  const mqDark = window.matchMedia("(prefers-color-scheme: dark)");
  function systemScheme() { return mqDark.matches ? "dark" : "light"; }
  function storedScheme() {
    try { return localStorage.getItem("color-scheme"); } catch { return null; }
  }
  function applyScheme(value) {
    if (meta) meta.content = value || "light dark";
  }
  const toggleBtn = document.querySelector("[data-theme-toggle]");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      const current = storedScheme() || systemScheme();
      const target = current === "dark" ? "light" : "dark";
      if (target === systemScheme()) {
        try { localStorage.removeItem("color-scheme"); } catch {}
        applyScheme(null);
      } else {
        try { localStorage.setItem("color-scheme", target); } catch {}
        applyScheme(target);
      }
      announce(
        isZh
          ? (target === "dark" ? "已切換為深色模式" : "已切換為淺色模式")
          : (target === "dark" ? "Switched to dark theme" : "Switched to light theme")
      );
    });
  }
  window.addEventListener("storage", (e) => {
    if (e.key === "color-scheme") applyScheme(e.newValue);
  });

  // 2. Scroll progress fallback when animation-timeline: scroll() is unsupported
  const bar = document.querySelector(".scroll-progress");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  if (bar && !reducedMotion.matches && (!window.CSS || !CSS.supports("animation-timeline", "scroll()"))) {
    const updateProgress = () => {
      const scrollable = document.documentElement.scrollHeight - window.innerHeight;
      const ratio = scrollable > 0 ? Math.min(1, Math.max(0, window.scrollY / scrollable)) : 0;
      bar.style.transform = `scaleX(${ratio})`;
    };
    window.addEventListener("scroll", updateProgress, { passive: true });
    window.addEventListener("resize", updateProgress, { passive: true });
    updateProgress();
  }

  // 3. Copy button on every pre.code-block
  document.querySelectorAll("pre.code-block").forEach((pre) => {
    const wrap = document.createElement("div");
    wrap.className = "code-wrap";
    pre.parentNode.insertBefore(wrap, pre);
    wrap.appendChild(pre);

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "copy-btn";
    btn.textContent = isZh ? "複製" : "Copy";
    btn.setAttribute("aria-label", isZh ? "複製程式碼" : "Copy code snippet");
    btn.addEventListener("click", async () => {
      const text = pre.innerText.replace(/\n$/, "");
      try {
        await navigator.clipboard.writeText(text);
        btn.textContent = isZh ? "已複製" : "Copied";
        announce(isZh ? "程式碼已複製到剪貼簿" : "Code copied to clipboard");
        setTimeout(() => { btn.textContent = isZh ? "複製" : "Copy"; }, 1600);
      } catch {
        btn.textContent = isZh ? "失敗" : "Error";
        setTimeout(() => { btn.textContent = isZh ? "複製" : "Copy"; }, 1600);
      }
    });
    wrap.appendChild(btn);
  });

  // 4. Native <dialog> lightbox for all diagram & screenshot figures
  const figures = Array.from(document.querySelectorAll("figure.diagram, figure.media-frame"));
  if (figures.length) {
    const dialog = document.createElement("dialog");
    dialog.className = "diagram-lightbox";
    dialog.setAttribute("aria-labelledby", "lightbox-title");
    dialog.innerHTML = `
      <div class="lightbox-bar">
        <p id="lightbox-title" class="lightbox-title"></p>
        <button type="button" class="lightbox-close">${isZh ? "關閉 (Esc)" : "Close (Esc)"}</button>
      </div>
      <div class="lightbox-stage"></div>
    `;
    document.body.appendChild(dialog);
    const titleEl = dialog.querySelector("#lightbox-title");
    const stageEl = dialog.querySelector(".lightbox-stage");
    dialog.querySelector(".lightbox-close").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog) dialog.close();
    });

    figures.forEach((fig) => {
      const cap = fig.querySelector("figcaption");
      const visual = fig.querySelector("svg, img");
      if (!cap || !visual) return;

      const textSpan = document.createElement("span");
      textSpan.className = "fig-text";
      while (cap.firstChild) textSpan.appendChild(cap.firstChild);
      cap.appendChild(textSpan);

      const zoomBtn = document.createElement("button");
      zoomBtn.type = "button";
      zoomBtn.className = "zoom-btn";
      zoomBtn.textContent = isZh ? "放大檢視" : "Inspect full size";
      zoomBtn.addEventListener("click", () => {
        titleEl.textContent = textSpan.textContent.trim();
        stageEl.innerHTML = "";
        const clone = visual.cloneNode(true);
        clone.removeAttribute("width");
        clone.removeAttribute("height");
        stageEl.appendChild(clone);
        dialog.showModal();
      });
      cap.appendChild(zoomBtn);
    });
  }

  // 5. Scroll-spy active link in sidebar TOC
  const tocLinks = Array.from(document.querySelectorAll(".toc-sidebar a[href^='#']"));
  if (tocLinks.length && "IntersectionObserver" in window) {
    const linkMap = new Map(tocLinks.map((a) => [a.getAttribute("href").slice(1), a]));
    const sections = Array.from(linkMap.keys())
      .map((id) => document.getElementById(id))
      .filter(Boolean);
    const setActive = (id) => {
      tocLinks.forEach((a) => a.classList.toggle("is-active", a === linkMap.get(id)));
    };
    const obs = new IntersectionObserver(
      (entries) => {
        const visible = entries.filter((e) => e.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (visible.length) setActive(visible[0].target.id);
      },
      { rootMargin: "-15% 0px -70% 0px", threshold: 0 }
    );
    sections.forEach((s) => obs.observe(s));
    if (sections.length) setActive(sections[0].id);
  }
})();
