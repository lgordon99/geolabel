(() => {
  const toggle = document.querySelector(".nav-toggle");
  const panel = document.querySelector(".nav-panel");

  if (toggle && panel) {
    toggle.addEventListener("click", () => {
      const open = panel.classList.toggle("is-open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  const copyIcon =
    '<svg class="copy-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
    '<path class="copy-icon-clone" d="M8 7a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-9a2 2 0 0 1-2-2V7zm-3 3a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2"/>' +
    '<path class="copy-icon-check" d="M5.5 12.5l3 3 6.5-7"/>' +
    "</svg>";

  function attachCopyButton(target, { wrapClass, label, getText }) {
    if (target.parentElement?.classList.contains(wrapClass)) return;

    const wrap = document.createElement("div");
    wrap.className = wrapClass;
    target.parentNode.insertBefore(wrap, target);
    wrap.appendChild(target);

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "copy-btn";
    btn.setAttribute("aria-label", label);
    btn.innerHTML = copyIcon;
    wrap.appendChild(btn);

    btn.addEventListener("click", async () => {
      const text = getText(target);
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        const range = document.createRange();
        range.selectNodeContents(target);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        document.execCommand("copy");
        selection.removeAllRanges();
      }
      btn.classList.add("is-copied");
      btn.setAttribute("aria-label", "Copied");
      window.setTimeout(() => {
        btn.classList.remove("is-copied");
        btn.setAttribute("aria-label", label);
      }, 1600);
    });
  }

  document.querySelectorAll("pre.code-block").forEach((pre) => {
    attachCopyButton(pre, {
      wrapClass: "code-block-wrap",
      label: "Copy code",
      getText: (el) => el.textContent ?? "",
    });
  });

  document.querySelectorAll("p.cite").forEach((cite) => {
    attachCopyButton(cite, {
      wrapClass: "cite-wrap",
      label: "Copy citation",
      getText: (el) => {
        const clone = el.cloneNode(true);
        clone.querySelectorAll("a[href]").forEach((a) => {
          a.replaceWith(document.createTextNode(a.href));
        });
        return (clone.textContent ?? "").replace(/\s+/g, " ").trim();
      },
    });
  });

  const reveal = document.querySelectorAll(".arch-block, .step, .flow-step, .page-link, .system-diagram, .patchify-diagram");
  if (!reveal.length) return;

  if (!("IntersectionObserver" in window)) {
    reveal.forEach((el) => el.classList.add("is-visible"));
    return;
  }

  const markVisible = (el, observer) => {
    el.classList.add("is-visible");
    observer.unobserve(el);
  };

  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) markVisible(entry.target, observer);
      });
    },
    { threshold: 0.18, rootMargin: "0px 0px -40px 0px" }
  );

  // Fire as soon as any part of the diagram enters the viewport (incl. on load).
  const diagramObserver = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) markVisible(entry.target, diagramObserver);
      });
    },
    { threshold: 0.02, rootMargin: "0px 0px 0px 0px" }
  );

  reveal.forEach((el, i) => {
    if (el.classList.contains("system-diagram") || el.classList.contains("patchify-diagram")) {
      diagramObserver.observe(el);
      return;
    }
    el.style.transitionDelay = `${Math.min(i % 3, 2) * 80}ms`;
    observer.observe(el);
  });
})();
