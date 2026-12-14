(function () {
  var nav = document.querySelector("nav"), menu = document.querySelector(".menu");
  menu.addEventListener("click", function () { nav.classList.toggle("open"); });
  var items = document.querySelectorAll(".reveal");
  if ("IntersectionObserver" in window) {
    document.documentElement.classList.add("js");
    var io = new IntersectionObserver(function (es) {
      es.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } });
    }, { threshold: 0.08 });
    items.forEach(function (el) { io.observe(el); });
  }
  document.querySelectorAll(".shot img").forEach(function (img) {
    img.addEventListener("click", function () {
      var box = document.createElement("div"); box.className = "zoom";
      var big = new Image(); big.src = img.src; big.alt = img.alt; box.appendChild(big);
      box.addEventListener("click", function () { box.remove(); });
      document.body.appendChild(box);
    });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") document.querySelectorAll(".zoom").forEach(function (z) { z.remove(); });
  });
})();
