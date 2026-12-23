// Progressive enhancements for the wardrobe pages. Every form works without
// this file: it only previews chosen photos and swaps the gallery image.
(function () {
  // Light / dark: follow the system until the reader pins a look with the toggle.
  var root = document.documentElement;

  function effectiveTheme() {
    var pinned = root.dataset.theme;
    if (pinned === "light" || pinned === "dark") return pinned;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }

  function paintTheme() {
    var theme = effectiveTheme();
    var toggle = document.querySelector("[data-theme-toggle]");
    if (toggle) {
      toggle.querySelector("use").setAttribute("href", theme === "dark" ? "#i-sun" : "#i-moon");
    }
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme === "dark" ? "#14120e" : "#f3eee4");
  }

  document.addEventListener("click", function (event) {
    if (!event.target.closest("[data-theme-toggle]")) return;
    var next = effectiveTheme() === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    try {
      localStorage.setItem("wi-theme", next);
    } catch (error) {
      /* private mode: the choice just does not persist */
    }
    paintTheme();
  });

  if (window.matchMedia) {
    var query = window.matchMedia("(prefers-color-scheme: dark)");
    if (query.addEventListener) query.addEventListener("change", paintTheme);
  }
  paintTheme();

  function preview(slot, file) {
    var image = slot.querySelector(".slot-preview");
    if (!image) return;
    if (slot.dataset.objectUrl) URL.revokeObjectURL(slot.dataset.objectUrl);
    if (file) {
      image.src = URL.createObjectURL(file);
      slot.dataset.objectUrl = image.src;
      slot.classList.add("has-photo");
    } else {
      image.removeAttribute("src");
      delete slot.dataset.objectUrl;
      slot.classList.remove("has-photo");
    }
  }

  document.addEventListener("change", function (event) {
    var input = event.target;
    if (input.matches(".slot input[type=file]")) {
      preview(input.closest(".slot"), input.files && input.files[0]);
      return;
    }
    if (input.matches(".dropzone input[type=file]")) {
      var zone = input.closest(".dropzone");
      var files = Array.prototype.slice.call(input.files || []);
      var strip = zone.querySelector(".dropzone-thumbs");
      var count = zone.querySelector("[data-count]");
      if (strip) {
        strip.innerHTML = "";
        files.slice(0, 12).forEach(function (file) {
          var image = document.createElement("img");
          image.alt = "";
          image.src = URL.createObjectURL(file);
          strip.appendChild(image);
        });
      }
      if (count) count.textContent = files.length ? "已选 " + files.length + " 张" : "";
      zone.classList.toggle("has-files", files.length > 0);
    }
  });

  document.addEventListener("click", function (event) {
    var thumb = event.target.closest("[data-swap]");
    if (!thumb) return;
    var main = document.querySelector(thumb.dataset.swapTarget || "#gallery-main");
    if (!main) return;
    main.src = thumb.dataset.swap;
    document.querySelectorAll(".gallery-thumbs .is-active").forEach(function (el) {
      el.classList.remove("is-active");
    });
    thumb.classList.add("is-active");
  });
})();
