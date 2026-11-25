// Cronómetro del estado actual y nota del corte de 24 h. El inicio viene del motor; aquí solo se cuenta.
(function () {
  "use strict";
  var crono = document.querySelector("[data-desde]");
  var salida = crono && crono.querySelector("[data-transcurrido]");
  var desde = crono && Date.parse(crono.getAttribute("data-desde"));
  function dos(n) { return (n < 10 ? "0" : "") + n; }
  function contar() {
    var s = Math.max(0, Math.floor((Date.now() - desde) / 1000));
    var d = Math.floor(s / 86400), h = Math.floor(s / 3600) % 24, m = Math.floor(s / 60) % 60;
    salida.textContent = d ? d + " d " + h + " h" : h ? h + " h " + dos(m) + " min" : m ? m + " min " + dos(s % 60) + " s" : s + " s";
  }
  if (salida && Number.isFinite(desde)) {
    contar();
    var reloj = setInterval(contar, 1000);
    document.addEventListener("visibilitychange", function () {
      clearInterval(reloj);
      if (!document.hidden) { contar(); reloj = setInterval(contar, 1000); }
    });
  }
  var nota = document.querySelector(".corte__nota[data-pos]");
  if (nota) {
    var pos = parseFloat(nota.getAttribute("data-pos"));
    nota.style.setProperty("--pos", pos + "%");
    nota.classList.toggle("corte__nota--inicio", pos < 45);
  }
})();

// El cursor compara el mismo intervalo en las dos series monitorizadas.
(function () {
  "use strict";
  var history = document.querySelector("[data-historico]");
  if (!history) return;
  var control = history.querySelector("[data-historico-control]");
  var interval = control.querySelector("input");
  var reading = control.querySelector("[data-historico-lectura]");
  var guides = history.querySelectorAll("[data-historico-guia]");
  var referenceTime = Date.parse(history.dataset.inicio);
  if (!Number.isFinite(referenceTime)) return;
  var formatter = new Intl.DateTimeFormat("es-CL", {
    timeZone: "America/Santiago", day: "2-digit", month: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23"
  });
  var byIndex = new Map();
  history.querySelectorAll("[data-historico-indice]").forEach(function (row) {
    byIndex.set(Number(row.dataset.historicoIndice), row);
  });
  var last = Number(interval.max);
  var lastMeasured = Array.from(byIndex.keys()).pop();
  if (lastMeasured === undefined) return;

  function show(index) {
    var row = byIndex.get(index);
    var time = formatter.format(new Date(referenceTime + index * 300000));
    var label;
    if (row) {
      var up = row.querySelector("[data-historico-disponibilidad]").textContent.trim();
      var latency = row.querySelector("[data-historico-latencia]").textContent.trim();
      label = time + " (Chile). Disponibilidad: " + up + ". Respuesta: " + latency + ".";
    } else {
      label = time + " (Chile). Sin datos en este intervalo.";
    }
    var x = (index + 0.5) * 3;
    guides.forEach(function (guide) {
      guide.setAttribute("x1", x);
      guide.setAttribute("x2", x);
    });
    interval.value = index;
    interval.setAttribute("aria-valuetext", label);
    reading.value = label;
  }

  interval.addEventListener("input", function () { show(Number(interval.value)); });
  history.querySelectorAll("[data-historico-grafico]").forEach(function (chart) {
    chart.addEventListener("click", function (event) {
      var rect = chart.getBoundingClientRect();
      if (!rect.width) return;
      var index = Math.floor(((event.clientX - rect.left) / rect.width) * (last + 1));
      show(Math.max(0, Math.min(last, index)));
    });
  });
  show(lastMeasured);
  history.classList.add("historico--explorable");
  control.hidden = false;
})();

// «Me pasa a mí, reportar»: baja al formulario y deja el foco en la primera opción.
(function () {
  "use strict";
  var ir = document.querySelector("[data-ir-reporte]");
  var form = document.getElementById("report-form");
  if (!ir || !form) return;
  ir.addEventListener("click", function (ev) {
    var primero = form.querySelector("button");
    if (!primero) return;
    ev.preventDefault();
    var quieto = matchMedia("(prefers-reduced-motion: reduce)").matches;
    form.closest("section").scrollIntoView({ behavior: quieto ? "auto" : "smooth", block: "center" });
    primero.focus({ preventScroll: true });
    history.replaceState(null, "", "#reportar");
  });
})();

// Un enlace interno a una sección con bloques plegados los abre (Mediciones, Reportes).
(function () {
  "use strict";
  function abrir() {
    var destino = location.hash && document.getElementById(location.hash.slice(1));
    if (!destino) return;
    var seccion = destino.closest("section") || destino;
    seccion.querySelectorAll("details.plegable").forEach(function (d) { d.open = true; });
  }
  window.addEventListener("hashchange", abrir);
  abrir();
})();
