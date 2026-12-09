(function () {
  "use strict";

  const sidebar = document.getElementById("sidebar");
  const menuBtn = document.getElementById("mobile-menu-btn");
  const searchInput = document.getElementById("doc-search");
  const searchStatus = document.getElementById("search-status");
  const navLinks = Array.from(document.querySelectorAll(".sidebar-nav a"));
  const sections = Array.from(document.querySelectorAll("section.doc-section"));

  if (menuBtn && sidebar) {
    menuBtn.addEventListener("click", () => {
      sidebar.classList.toggle("open");
    });
  }

  navLinks.forEach((lnk) => {
    lnk.addEventListener("click", () => {
      if (sidebar) sidebar.classList.remove("open");
    });
  });

  // Interactive checklist state for Cloudflare API token setup
  document.querySelectorAll('.token-checklist input[type="checkbox"]').forEach((box) => {
    box.addEventListener("change", () => {
      const item = box.closest(".check-item");
      if (item) {
        item.classList.toggle("checked", box.checked);
      }
    });
  });

  // Live sidebar + section filter
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      const q = searchInput.value.trim().toLowerCase();
      if (!q) {
        sections.forEach((s) => s.classList.remove("search-hidden"));
        navLinks.forEach((a) => a.classList.remove("hidden-by-search"));
        if (searchStatus) searchStatus.textContent = "";
        return;
      }
      let matches = 0;
      const visibleIds = new Set();
      sections.forEach((sec) => {
        const text = sec.textContent.toLowerCase();
        const hit = text.includes(q);
        sec.classList.toggle("search-hidden", !hit);
        if (hit) {
          matches += 1;
          visibleIds.add(sec.id);
        }
      });
      navLinks.forEach((a) => {
        const targetId = (a.getAttribute("href") || "").replace(/^#/, "");
        const keep = visibleIds.has(targetId) || a.textContent.toLowerCase().includes(q);
        a.classList.toggle("hidden-by-search", !keep);
      });
      if (searchStatus) {
        searchStatus.textContent = matches + " section(s) trouvée(s)";
      }
    });
  }

  // Scrollspy active link highlight
  const updateActive = () => {
    let current = sections[0] ? sections[0].id : "";
    for (const sec of sections) {
      if (sec.classList.contains("search-hidden")) continue;
      const rect = sec.getBoundingClientRect();
      if (rect.top <= 110) {
        current = sec.id;
      }
    }
    navLinks.forEach((a) => {
      const id = (a.getAttribute("href") || "").replace(/^#/, "");
      a.classList.toggle("active", id === current);
    });
  };
  window.addEventListener("scroll", updateActive, { passive: true });
  updateActive();

  // Copy XML repo URL helper
  const copyBtn = document.getElementById("copy-repo-xml-btn");
  const repoUrlEl = document.getElementById("repo-xml-url");
  if (copyBtn && repoUrlEl) {
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(repoUrlEl.textContent.trim());
        copyBtn.textContent = "Copié";
        setTimeout(() => {
          copyBtn.textContent = "Copier l'URL";
        }, 1800);
      } catch (_e) {
        copyBtn.textContent = "Copié";
      }
    });
  }
})();
