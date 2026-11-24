// El mismo refresco de /api/estado alimenta el grafo y la portada. Los pulsos son ilustrativos.
(function () {
  "use strict";
  var graph = document.querySelector("[data-red]");
  if (!graph) return;
  var svg = graph.querySelector("svg");
  var layer = graph.querySelector("[data-pulsos]");
  var card = graph.querySelector("[data-red-ficha]");
  var nodes = Array.from(graph.querySelectorAll("[data-nodo]"));
  var reduced = matchMedia("(prefers-reduced-motion: reduce)");
  var touch = matchMedia("(hover: none)");
  var labels = { operativo: "Funciona", mantenimiento: "En mantenimiento", degradado: "Lento",
    problemas: "Con problemas", caido: "Caído", desconocido: "Sin datos" };
  var inspected, tapped, ticker;
  var onscreen = !("IntersectionObserver" in window);
  var connected = true;
  var animations = new Set();
  var next = 0;

  function state(node) {
    var value = Array.from(node.classList).find(function (name) { return name.startsWith("row-"); });
    return value ? value.slice(4) : "desconocido";
  }

  function show(node) {
    inspected = node;
    var current = state(node);
    var name = document.createElement("strong");
    name.textContent = node.dataset.nombre;
    var label = document.createElement("span");
    label.className = "st st-" + current;
    label.textContent = labels[current];
    var metrics = document.createElement("dl");
    function row(label, value) {
      var pair = document.createElement("div");
      var key = document.createElement("dt");
      var result = document.createElement("dd");
      key.textContent = label;
      result.textContent = value;
      pair.append(key, result);
      metrics.append(pair);
    }
    var evaluated = node.dataset.evaluado;
    row("Última evaluación", evaluated ? new Date(evaluated).toLocaleTimeString("es-CL", {
      hour: "2-digit", minute: "2-digit", timeZone: "America/Santiago"
    }) + " (Chile)" : "Sin dato reciente");
    row("Respuesta mediana", node.dataset.latencia ? node.dataset.latencia + " ms" : "Sin dato");
    row("Ubicaciones con datos", node.dataset.ubicaciones || "0");
    row("Reportes recientes", node.dataset.reportes || "Sin dato");
    var link = card.querySelector("a");
    if (!link) link = document.createElement("a");
    link.href = node.getAttribute("href");
    link.textContent = "Abrir ficha del servicio";
    if (document.activeElement === link) {
      card.firstElementChild.replaceWith(name);
      card.querySelector(".st").replaceWith(label);
      card.querySelector("dl").replaceWith(metrics);
    } else {
      card.replaceChildren(name, label, metrics, link);
    }
    card.classList.toggle("red__ficha--inicio", Number(node.dataset.x) > 320);
    card.hidden = false;
    graph.classList.add("red--enfoque");
    nodes.forEach(function (n) { n.classList.toggle("red__nodo--activo", n === node); });
    graph.querySelectorAll("[data-linea]").forEach(function (line) {
      line.classList.toggle("red__linea--activa", line.dataset.linea === node.dataset.slug);
    });
  }

  function hide() {
    inspected = tapped = null;
    card.hidden = true;
    graph.classList.remove("red--enfoque");
    graph.querySelectorAll(".red__nodo--activo, .red__linea--activa").forEach(function (el) {
      el.classList.remove("red__nodo--activo", "red__linea--activa");
    });
  }

  nodes.forEach(function (node) {
    node.addEventListener("pointerenter", function (event) { if (event.pointerType === "mouse") show(node); });
    node.addEventListener("focus", function () { show(node); });
    node.addEventListener("click", function (event) {
      if (touch.matches && event.detail && tapped !== node) {
        event.preventDefault();
        tapped = node;
        show(node);
      }
    });
  });
  graph.addEventListener("pointerleave", function (event) {
    if (event.pointerType === "mouse" && !graph.contains(document.activeElement)) hide();
  });
  graph.addEventListener("focusout", function (event) {
    if (event.relatedTarget && !graph.contains(event.relatedTarget)) hide();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && inspected) {
      var node = inspected;
      if (card.contains(document.activeElement)) node.focus({ preventScroll: true });
      hide();
    }
  });
  document.addEventListener("pointerdown", function (event) { if (!graph.contains(event.target)) hide(); });

  function animate(el, frames, options) {
    var anim = el.animate(frames, options);
    animations.add(anim);
    anim.finished.catch(function () {}).finally(function () { animations.delete(anim); });
    return anim;
  }
  function pulse() {
    var available = nodes.filter(function (node) { return state(node) !== "desconocido"; });
    if (!available.length) return;
    var node = available[next++ % available.length];
    var dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    dot.setAttribute("class", "red__pulso");
    dot.setAttribute("r", "3.2");
    dot.setAttribute("cx", "320");
    dot.setAttribute("cy", "320");
    layer.append(dot);
    var x = Number(node.dataset.x) - 320;
    var y = Number(node.dataset.y) - 320;
    animate(dot, [{ transform: "translate(0, 0)", opacity: 0 }, { opacity: 0.85, offset: 0.2 },
      { transform: "translate(" + x + "px," + y + "px)", opacity: 0.15 }
    ], { duration: 1450, easing: "linear" }).finished.catch(function () {}).finally(function () { dot.remove(); });
  }
  function moving() { return connected && onscreen && !document.hidden && !reduced.matches && typeof svg.animate === "function"; }
  function motion() {
    graph.classList.toggle("red--quieto", !moving());  // el barrido se detiene con el resto
    if (moving()) {
      if (!ticker) ticker = setInterval(pulse, 3500);
      return;
    }
    clearInterval(ticker);
    ticker = null;
    animations.forEach(function (anim) { anim.cancel(); });
  }
  document.addEventListener("visibilitychange", motion);
  if (reduced.addEventListener) reduced.addEventListener("change", motion);
  if ("IntersectionObserver" in window) {
    new IntersectionObserver(function (entries) { onscreen = entries[0].isIntersecting; motion(); }).observe(svg);
  }
  motion();

  var previous = new Map(nodes.map(function (node) { return [node.dataset.slug, state(node)]; }));
  document.addEventListener("isdown:estado", function (event) {
    var data = event.detail;
    var services = new Map(data.servicios.map(function (svc) { return [svc.slug, svc]; }));
    var counts = {};
    var changed = false;
    services.forEach(function (svc) { counts[svc.estado] = (counts[svc.estado] || 0) + 1; });
    var total = Math.max(1, services.size), arcOffset = 0, barOffset = 0;
    var circle = 2 * Math.PI * 52;
    graph.querySelectorAll("[data-arco]").forEach(function (item) {
      var portion = circle * (counts[item.dataset.arco] || 0) / total;
      item.setAttribute("stroke-dasharray", Math.max(0, portion - 1.5) + " " + circle);
      item.setAttribute("stroke-dashoffset", -arcOffset);
      arcOffset += portion;
    });
    document.querySelectorAll("[data-reparto]").forEach(function (item) {
      var portion = 1000 * (counts[item.dataset.reparto] || 0) / total;
      item.setAttribute("x", barOffset);
      item.setAttribute("width", Math.max(0, portion - 1));
      barOffset += portion;
    });
    graph.querySelector("[data-red-total]").textContent = services.size + " servicios";
    nodes.forEach(function (node) {
      var slug = node.dataset.slug;
      var svc = services.get(slug);
      if (!svc) return;
      var evidence = (data.red || {})[slug];
      if (evidence) {
        node.dataset.evaluado = evidence.evaluado;
        node.dataset.latencia = evidence.latencia ?? "";
        node.dataset.ubicaciones = evidence.ubicaciones;
      }
      node.dataset.reportes = svc.estado === "desconocido" ? "" : (svc.reportes_recientes ?? "");
      node.setAttribute("aria-label", svc.nombre + ", " + labels[svc.estado]);
      if (previous.get(slug) !== svc.estado) {
        changed = true;
        if (moving()) animate(node.querySelector(".red__halo"), [{ opacity: 0.85, transform: "scale(.65)" },
          { opacity: 0.2, transform: "scale(1.4)" }], { duration: 480 });
      }
      previous.set(slug, svc.estado);
    });
    if (changed) document.querySelector("[data-resumen-cambio]").hidden = false;
    connected = true;
    graph.querySelector("[data-red-sin-conexion]").hidden = true;
    if (inspected) show(inspected);
    motion();
  });
  document.addEventListener("isdown:sin-conexion", function () {
    connected = false;
    graph.querySelector("[data-red-sin-conexion]").hidden = false;
    motion();
  });
})();
