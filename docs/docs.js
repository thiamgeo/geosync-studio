(function () {
  "use strict";

  const sidebar = document.getElementById("sidebar");
  const backdrop = document.getElementById("sidebar-backdrop");
  const menuBtn = document.getElementById("mobile-menu-btn");
  const searchInput = document.getElementById("doc-search");
  const searchStatus = document.getElementById("search-status");
  const navLinks = Array.from(document.querySelectorAll(".sidebar-nav a"));
  const sections = Array.from(document.querySelectorAll("section.doc-section"));

  function setSidebarOpen(open) {
    if (sidebar) sidebar.classList.toggle("open", open);
    if (backdrop) backdrop.classList.toggle("open", open);
  }

  if (menuBtn && sidebar) {
    menuBtn.addEventListener("click", () => {
      setSidebarOpen(!sidebar.classList.contains("open"));
    });
  }

  if (backdrop) {
    backdrop.addEventListener("click", () => setSidebarOpen(false));
  }

  navLinks.forEach((lnk) => {
    lnk.addEventListener("click", () => setSidebarOpen(false));
  });

  // Tap/click any screenshot to inspect full screen
  const lightbox = document.createElement("div");
  lightbox.className = "img-lightbox";
  lightbox.setAttribute("role", "dialog");
  lightbox.setAttribute("aria-modal", "true");
  const lightboxImg = document.createElement("img");
  lightboxImg.alt = "";
  const lightboxClose = document.createElement("button");
  lightboxClose.type = "button";
  lightboxClose.className = "img-lightbox-close";
  lightboxClose.setAttribute("aria-label", "Fermer l'image");
  lightboxClose.textContent = "×";
  lightbox.appendChild(lightboxImg);
  lightbox.appendChild(lightboxClose);
  document.body.appendChild(lightbox);

  function closeLightbox() {
    lightbox.classList.remove("open");
    lightboxImg.removeAttribute("src");
  }

  document.querySelectorAll(".figure img").forEach((img) => {
    img.addEventListener("click", () => {
      lightboxImg.src = img.src;
      lightboxImg.alt = img.alt || "";
      lightbox.classList.add("open");
    });
  });

  lightboxClose.addEventListener("click", closeLightbox);
  lightbox.addEventListener("click", (e) => {
    if (e.target === lightbox) closeLightbox();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      setSidebarOpen(false);
      closeLightbox();
    }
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
})();
