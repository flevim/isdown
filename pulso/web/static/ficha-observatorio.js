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
