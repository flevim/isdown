// Pulso: actualización automática de estados y botón de reportes. Sin cookies ni rastreadores.
(function () {
  "use strict";
  var LABELS = { operativo: "Funciona", mantenimiento: "En mantenimiento", degradado: "Lento",
    problemas: "Con problemas", caido: "Caído", desconocido: "Sin datos" };

  function refresh() {
    var nodes = document.querySelectorAll("[data-slug]");
    var chip = document.querySelector("[data-barra]");
    if (!nodes.length && !chip) return;
    var graph = document.querySelectorAll("[data-nodo]");
    var slugs = Array.from(graph, function (node) { return node.getAttribute("data-slug"); });
    var confirmando = document.querySelector("[data-confirmando]");
    var params = new URLSearchParams();
    if (slugs.length) params.set("red", slugs.join(","));
    if (confirmando) params.set("ficha", confirmando.dataset.confirmando);
    var url = "/api/estado" + (params.toString() ? "?" + params : "");
    fetch(url, { headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) { sinConexion(); return; }
        var alarm = document.getElementById("alerta-global");
        if (alarm) {
          var a = alarm.querySelector("[data-alerta-texto]");
          if (data.alerta_global) {
            a.textContent = data.alerta_global.texto;
            a.setAttribute("href", data.alerta_global.url);
            alarm.hidden = false;
          } else {
            alarm.hidden = true;
          }
        }
        // En la pestaña del navegador: "(2) ¿Está caído?…" cuando hay servicios caídos o con problemas.
        // La barra, la pestaña y la portada de Chile y global cuentan solo Chile y global.
        var enChile = data.servicios.filter(function (x) { return x.pais === "CL" || x.pais === "global"; });
        var enAlcance = document.querySelector("[data-alcance=chile]") ? enChile : data.servicios;
        var malos = enChile.filter(function (x) { return x.estado === "caido" || x.estado === "problemas"; }).length;
        document.title = (malos ? "(" + malos + ") " : "") + document.title.replace(/^\(\d+\) /, "");
        var bySlug = {};
        data.servicios.forEach(function (s) { bySlug[s.slug] = s; });
        var cambioFicha = Boolean(confirmando && data.confirmando === false);
        nodes.forEach(function (el) {
          var s = bySlug[el.getAttribute("data-slug")];
          if (!s) return;
          var rowState = Array.from(el.classList).find(function (clase) { return clase.startsWith("row-"); });
          // En la ficha, el titular y el cronómetro los arma el servidor: si el estado cambió, se recarga.
          if (el.classList.contains("answer__plate")) {
            if (rowState && rowState !== "row-" + s.estado) cambioFicha = true;
            return;
          }
          if (rowState) el.classList.replace(rowState, "row-" + s.estado);
          var st = el.querySelector("[data-state]");
          if (st) { st.className = "st st-" + s.estado; st.textContent = LABELS[s.estado] || s.estado; }
          // El estado actual puede mejorar durante la verificación. El cierre lo confirma el servidor.
          if (el.classList.contains("feed__item")) {
            var volvio = s.estado === "operativo";
            el.classList.toggle("feed__item--volvio", volvio);
            if (st && volvio) st.textContent = "Responde ahora";
          }
        });
        // El recuadro «Fallando ahora» sigue el color de lo que queda fallando en la lista.
        var recuadro = document.querySelector("[data-fallando]");
        if (recuadro) {
          var activas = Array.from(recuadro.querySelectorAll(".feed__item:not(.feed__item--volvio)"));
          var hayCaido = activas.some(function (f) { return f.classList.contains("row-caido"); });
          recuadro.classList.toggle("ahora--caido", hayCaido);
          recuadro.classList.toggle("ahora--problemas", !hayCaido && activas.length > 0);
        }
        if (cambioFicha) {
          var ultimo = 0;
          try { ultimo = Number(sessionStorage.getItem("isdown-recarga")) || 0; } catch (e) { /* sin almacenamiento */ }
          if (Date.now() - ultimo > 60000) {  // como mucho una recarga por minuto
            try { sessionStorage.setItem("isdown-recarga", String(Date.now())); } catch (e) { /* sin almacenamiento */ }
            location.reload();
            return;
          }
        }
        contar(enAlcance);
        pintarBarra(enChile);
        stamp(data.generado);
        document.body.classList.remove("sin-conexion");
        document.dispatchEvent(new CustomEvent("isdown:estado", { detail: data }));
      })
      .catch(sinConexion);  // sin conexión: se reintenta en el próximo ciclo
  }
  // Estado de conexión con isdown: se avisa sin borrar lo último que se sabía.
  function sinConexion() {
    document.body.classList.add("sin-conexion");
    document.querySelectorAll("[data-actualizado]").forEach(function (el) {
      el.textContent = "Sin conexión con isdown. Mostramos lo último que sabíamos; reintentamos en un minuto.";
    });
    document.dispatchEvent(new CustomEvent("isdown:sin-conexion"));
  }
  // Se publica el valor real y se anima su énfasis visual, sin mostrar totales intermedios.
  var quieto = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)");
  function contar(servicios) {
    var n = { operativo: 0, problemas: 0, caido: 0, desconocido: 0, mantenimiento: 0 };
    servicios.forEach(function (x) {
      var k = x.estado === "degradado" ? "problemas" : x.estado;
      if (k in n) n[k]++;
    });
    document.querySelectorAll("[data-contador]").forEach(function (el) {
      var value = n[el.getAttribute("data-contador")];
      if (value === undefined || Number(el.textContent) === value) return;
      el.textContent = value;
      if (el.parentElement && !el.parentElement.classList.contains("stat--none")) el.parentElement.classList.toggle("stat--cero", !value);
      var bounds = el.getBoundingClientRect();
      if (!document.hidden && bounds.bottom > 0 && bounds.top < innerHeight && !(quieto && quieto.matches) && el.animate) {
        el.animate([{ opacity: 0.45, transform: "translateY(2px)" }, { opacity: 1, transform: "none" }], 240);
      }
    });
  }
  // Estado en la barra superior: se mantiene al día con la misma lectura que la portada.
  function pintarBarra(servicios) {
    var chip = document.querySelector("[data-barra]");
    if (!chip) return;
    var caidos = 0, problemas = 0;
    servicios.forEach(function (x) { if (x.estado === "caido") caidos++; else if (x.estado === "problemas" || x.estado === "degradado") problemas++; });
    var partes = [];
    if (caidos) partes.push(caidos + (caidos === 1 ? " caído" : " caídos"));
    if (problemas) partes.push(problemas + " con problemas");
    var tono = caidos ? "down" : problemas ? "warn" : "up";
    chip.className = "slab__estado slab__estado--" + tono;
    chip.setAttribute("href", partes.length ? "/incidentes" : "/");
    var completo = partes.length ? partes.join(", ") : "Todo funciona";
    chip.querySelector("[data-barra-texto]").textContent = partes.length ? partes[0] : "Todo funciona";  // la barra muestra lo más grave
    chip.setAttribute("title", completo);
    chip.setAttribute("aria-label", completo + (partes.length ? ". Ver incidentes" : ""));
  }

  // Hora de la última actualización, junto al botón "Actualizar" (que recarga la página).
  function stamp(generated) {
    if (!generated) return;
    var t = new Date(generated).toLocaleTimeString("es-CL", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "America/Santiago" });
    document.querySelectorAll("[data-actualizado]").forEach(function (el) {
      el.textContent = "Actualizado a las " + t + ". Se actualiza solo cada minuto.";
    });
  }
  setInterval(refresh, 60000);

  // "Buscar" de la barra inferior: lleva el foco al buscador de la página (sin JS, el enlace igual llega).
  function focusSearch(id) {
    var input = document.getElementById(id);
    if (!input) return false;
    input.scrollIntoView({ block: "center" });
    input.focus({ preventScroll: true });
    return true;
  }
  document.querySelectorAll("[data-focus]").forEach(function (link) {
    link.addEventListener("click", function (ev) {
      if (focusSearch(link.getAttribute("data-focus"))) ev.preventDefault();
    });
  });
  if (location.hash === "#q") focusSearch("q");

  // Buscador predictivo: sugiere servicios mientras se escribe, aunque el nombre no esté exacto.
  // Sin JS, el formulario sigue buscando igual en la portada.
  var STATE_SHORT = LABELS;
  function predictive(input) {
    var form = input.form;
    var list = document.createElement("ul");
    var listId = input.id + "-sugerencias";
    list.id = listId;
    list.className = "suggest";
    list.setAttribute("role", "listbox");
    list.hidden = true;
    (input.closest(".directorio-busqueda__consulta") || form).appendChild(list);
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-controls", listId);
    input.setAttribute("aria-expanded", "false");
    var items = [], active = -1, timer = null, seq = 0;

    function close() { list.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); active = -1; }
    function mark(i) {
      items.forEach(function (li, k) { li.setAttribute("aria-selected", k === i ? "true" : "false"); });
      active = i;
      if (i >= 0) input.setAttribute("aria-activedescendant", items[i].id); else input.removeAttribute("aria-activedescendant");
    }
    function render(res) {
      list.textContent = "";
      items = res.map(function (r, i) {
        var li = document.createElement("li");
        li.id = listId + "-" + i;
        li.setAttribute("role", "option");
        li.className = "suggest__item row-" + r.estado;
        var a = document.createElement("a");
        a.href = "/s/" + encodeURIComponent(r.slug);
        a.tabIndex = -1;
        var name = document.createElement("span");
        name.className = "suggest__name";
        name.textContent = r.nombre;
        var meta = document.createElement("span");
        meta.className = "suggest__meta";
        meta.textContent = r.categoria + " · " + r.pais;
        var st = document.createElement("span");
        st.className = "st st-" + r.estado;
        st.textContent = STATE_SHORT[r.estado] || r.estado;
        a.appendChild(name); a.appendChild(meta); a.appendChild(st);
        li.appendChild(a);
        li.addEventListener("mousedown", function (ev) { ev.preventDefault(); location.href = a.href; });
        list.appendChild(li);
        return li;
      });
      if (res.length && res[0].aproximado) {
        var hint = document.createElement("li");
        hint.className = "suggest__hint";
        hint.setAttribute("role", "presentation");
        hint.textContent = "Quizás buscabas:";
        list.insertBefore(hint, list.firstChild);
      }
      mark(-1);
      list.hidden = !items.length;
      input.setAttribute("aria-expanded", items.length ? "true" : "false");
    }
    function query() {
      var q = input.value.trim();
      if (q.length < 2) { close(); return; }
      var my = ++seq;
      fetch("/api/buscar?q=" + encodeURIComponent(q), { headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : { resultados: [] }; })
        .then(function (d) { if (my === seq) render(d.resultados || []); })
        .catch(function () { close(); });
    }
    input.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(query, 120); });
    input.addEventListener("focus", function () { if (items.length && input.value.trim().length >= 2) { list.hidden = false; input.setAttribute("aria-expanded", "true"); } });
    input.addEventListener("blur", function () { setTimeout(close, 100); });
    input.addEventListener("keydown", function (ev) {
      if (list.hidden || !items.length) return;
      if (ev.key === "ArrowDown") { ev.preventDefault(); mark((active + 1) % items.length); }
      else if (ev.key === "ArrowUp") { ev.preventDefault(); mark(active <= 0 ? items.length - 1 : active - 1); }
      else if (ev.key === "Escape") { close(); }
      else if (ev.key === "Enter" && active >= 0) { ev.preventDefault(); location.href = items[active].querySelector("a").href; }
    });
  }
  ["q", "q-top"].forEach(function (id) { var el = document.getElementById(id); if (el && el.form) predictive(el); });

  var form = document.getElementById("report-form");
  var otroBtn = document.querySelector("[data-mostrar-otro]");
  if (otroBtn) {
    otroBtn.addEventListener("click", function () {
      var box = document.getElementById("otro-box");
      box.hidden = !box.hidden;
      otroBtn.setAttribute("aria-expanded", box.hidden ? "false" : "true");
      if (!box.hidden) box.querySelector("textarea").focus();
    });
  }
  if (form) {
    var msg = document.getElementById("report-msg");
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var tipo = ev.submitter ? ev.submitter.value : "otro";
      var buttons = form.querySelectorAll("button");
      buttons.forEach(function (b) { b.disabled = true; });
      fetch("/api/reportar/" + encodeURIComponent(form.getAttribute("data-slug")), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tipo: tipo, texto: tipo === "otro" && form.elements.texto ? form.elements.texto.value : "",
                               sitio_web: form.elements.sitio_web.value })
      })
        .then(function (r) { return r.json().catch(function () { return {}; }); })
        .then(function (d) { msg.textContent = d.mensaje || "Gracias por tu reporte."; })
        .catch(function () { msg.textContent = "No pudimos registrar el reporte. Intenta de nuevo."; buttons.forEach(function (b) { b.disabled = false; }); });
    });
  }
  // ---------- Directorio por categorías. La vista previa siempre muestra los primeros resultados del filtro.
  var directorio = document.querySelector("[data-directorio]");
  if (directorio) {
    var filtroPais = directorio.querySelector("[data-filtro-pais]");
    var filtroEstado = directorio.querySelector("[data-filtro-estado]");
    var filtros = directorio.querySelector("[data-directorio-filtros]");
    var soloFavoritos = directorio.querySelector("[data-directorio-favoritos]");
    var indice = directorio.querySelector("[data-directorio-indice]");
    var expandir = directorio.querySelector("[data-directorio-expandir]");
    var total = document.querySelector("[data-directorio-total]");
    var vacio = directorio.querySelector("[data-directorio-vacio]");
    var limite = Number(directorio.getAttribute("data-vista-previa"));
    var cajas = Array.from(directorio.querySelectorAll("[data-board]")).map(function (caja) {
      return {
        caja: caja,
        filas: Array.from(caja.querySelectorAll("[data-pais]")),
        resumen: caja.querySelector("[data-directorio-resumen]"),
        mas: caja.querySelector("[data-directorio-mas]"),
        resto: caja.querySelector("[data-directorio-resto]"),
        cuenta: caja.querySelector("[data-directorio-cuenta]")
      };
    });
    var atajos = Array.from(indice.querySelectorAll("[data-directorio-atajo]"));

    function extensionesVisibles() {
      return Array.from(directorio.querySelectorAll("[data-directorio-mas]:not([hidden])"));
    }

    function rotularExpansion() {
      var extensiones = extensionesVisibles();
      var abiertas = extensiones.length > 0 && extensiones.every(function (item) { return item.open; });
      expandir.hidden = !extensiones.length;
      expandir.setAttribute("aria-expanded", String(abiertas));
      expandir.textContent = abiertas ? "Contraer categorías" : "Expandir categorías";
    }

    function ordenarFilas(lista, filas) {
      if (!lista) return;
      var anteriores = Array.from(lista.children).filter(function (fila) { return !fila.hidden; });
      if (filas.length !== anteriores.length || filas.some(function (fila, i) { return fila !== anteriores[i]; })) {
        lista.append.apply(lista, filas);
      }
    }

    function filtrarDirectorio() {
      var pais = filtroPais ? filtroPais.value : "";
      var estado = filtroEstado ? filtroEstado.value : directorio.getAttribute("data-estado-inicial");
      var favoritosActivos = soloFavoritos.getAttribute("aria-pressed") === "true";
      var guardados = favoritosActivos ? new Set(pinned().map(function (p) { return p.slug; })) : null;
      var foco = document.activeElement;
      var resultados = 0;
      cajas.forEach(function (grupo, i) {
        var coincidencias = grupo.filas.filter(function (fila) {
          var origen = fila.getAttribute("data-pais");
          var coincide = (!pais || origen === pais || origen === "global") && (!estado || fila.classList.contains("row-" + estado)) &&
            (!guardados || guardados.has(fila.getAttribute("data-slug")));
          fila.hidden = !coincide;
          return coincide;
        });
        ordenarFilas(grupo.resumen, coincidencias.slice(0, limite));
        ordenarFilas(grupo.resto, coincidencias.slice(limite));
        var encontrados = coincidencias.length;
        grupo.caja.hidden = !encontrados;
        atajos[i].hidden = !encontrados;
        grupo.cuenta.textContent = encontrados + (encontrados === 1 ? " servicio" : " servicios");
        if (grupo.mas) {
          var extras = Math.max(0, encontrados - limite);
          grupo.mas.hidden = !extras;
          grupo.mas.querySelector("[data-directorio-ver]").textContent = "Ver " + extras + " más";
        }
        resultados += encontrados;
      });
      if (total && total.textContent !== String(resultados)) total.textContent = resultados;
      vacio.hidden = !!resultados;
      indice.hidden = !resultados;
      rotularExpansion();
      if (directorio.contains(foco) && !foco.closest("[hidden]") && document.activeElement !== foco) {
        foco.focus({ preventScroll: true });
      }
    }

    function filtrosDesdeUrl() {
      var valores = new URLSearchParams(window.location.search);
      filtroPais.value = valores.get("directorio_pais") || "";
      filtroEstado.value = valores.get("directorio_estado") || "";
      filtrarDirectorio();
    }

    function guardarFiltros() {
      var url = new URL(window.location.href);
      [["directorio_pais", filtroPais.value], ["directorio_estado", filtroEstado.value]].forEach(function (par) {
        if (par[1]) url.searchParams.set(par[0], par[1]);
        else url.searchParams.delete(par[0]);
      });
      window.history.replaceState(window.history.state, "", url);
      filtrarDirectorio();
    }

    function abrirCategoria(fragmento) {
      var caja = document.getElementById(fragmento.slice(1));
      if (!caja || !directorio.contains(caja) || caja.hidden) return;
      var mas = caja.querySelector("[data-directorio-mas]");
      if (mas && !mas.hidden) mas.open = true;
    }

    expandir.addEventListener("click", function () {
      var extensiones = extensionesVisibles();
      var abrir = extensiones.some(function (item) { return !item.open; });
      extensiones.forEach(function (item) { item.open = abrir; });
      rotularExpansion();
    });
    cajas.forEach(function (grupo) {
      if (grupo.mas) grupo.mas.addEventListener("toggle", rotularExpansion);
    });
    atajos.forEach(function (atajo) {
      atajo.addEventListener("click", function () {
        abrirCategoria(atajo.hash);
        indice.open = false;
      });
    });
    if (filtros) {
      filtros.hidden = false;
      filtroPais.addEventListener("change", guardarFiltros);
      filtroEstado.addEventListener("change", guardarFiltros);
      window.addEventListener("popstate", filtrosDesdeUrl);
      if (new URLSearchParams(window.location.search).has("directorio_pais") ||
          new URLSearchParams(window.location.search).has("directorio_estado")) filtrosDesdeUrl();
    }
    function ofrecerFavoritos() {
      soloFavoritos.hidden = !pinned().length;
      if (soloFavoritos.hidden) soloFavoritos.setAttribute("aria-pressed", "false");
    }
    soloFavoritos.addEventListener("click", function () {
      soloFavoritos.setAttribute("aria-pressed", String(soloFavoritos.getAttribute("aria-pressed") !== "true"));
      filtrarDirectorio();
    });
    window.addEventListener("storage", function (ev) {
      if (ev.key !== KEY && ev.key !== null) return;
      ofrecerFavoritos();
      filtrarDirectorio();
    });
    Promise.resolve().then(ofrecerFavoritos);
    document.addEventListener("isdown:estado", function () {
      if ((filtroEstado && filtroEstado.value) || directorio.getAttribute("data-estado-inicial")) filtrarDirectorio();
    });
    window.addEventListener("hashchange", function () { abrirCategoria(location.hash); });
    abrirCategoria(location.hash);
    rotularExpansion();
  }

  // ---------- Mis servicios: se guardan solo en este navegador (localStorage), sin cuenta ni cookies.
  var KEY = "isdown:fijados";
  function pinned() {
    try { var v = JSON.parse(localStorage.getItem(KEY) || "[]"); return Array.isArray(v) ? v : []; }
    catch (e) { return []; }
  }
  function savePinned(list) { try { localStorage.setItem(KEY, JSON.stringify(list.slice(0, 30))); } catch (e) { /* modo privado */ } }

  var pinBtn = document.querySelector("[data-fijar]");
  if (pinBtn) {
    var slug = pinBtn.getAttribute("data-fijar");
    var paint = function () {
      var on = pinned().some(function (p) { return p.slug === slug; });
      pinBtn.textContent = on ? "En mi radar ★" : "Agregar a mi radar";
      pinBtn.setAttribute("aria-pressed", on ? "true" : "false");
    };
    pinBtn.addEventListener("click", function () {
      var list = pinned(), i = -1;
      list.forEach(function (p, k) { if (p.slug === slug) i = k; });
      if (i >= 0) list.splice(i, 1); else list.push({ slug: slug, nombre: pinBtn.getAttribute("data-nombre") });
      savePinned(list);
      paint();
      try {  // analítica anónima: solo el evento y el slug
        fetch("/api/eventos", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({ evento: i >= 0 ? "favorito_eliminado" : "favorito_agregado", clave: slug }) })
          .catch(function () {});
      } catch (e) { /* sin red */ }
    });
    paint();
    pinBtn.hidden = false;
  }

  var mine = document.querySelector("[data-mis-servicios]");
  if (mine && pinned().length) {
    var ul = document.createElement("ul");
    ul.className = "mine";
    pinned().forEach(function (p) {
      var li = document.createElement("li");
      li.className = "row-desconocido";
      li.setAttribute("data-slug", p.slug);
      var a = document.createElement("a");
      a.href = "/s/" + encodeURIComponent(p.slug);
      a.textContent = p.nombre || p.slug;
      var st = document.createElement("span");
      st.className = "st st-desconocido";
      st.setAttribute("data-state", "");
      st.textContent = LABELS.desconocido;
      li.appendChild(a); li.appendChild(st);
      ul.appendChild(li);
    });
    mine.textContent = "";
    mine.appendChild(ul);
    refresh();  // trae el estado actual de cada uno
  }

  // ---------- Compartir: menú nativo del celular, o copiar el enlace.
  var shareBtn = document.querySelector("[data-compartir]");
  if (shareBtn) {
    var shareLabel = shareBtn.textContent;
    shareBtn.hidden = !navigator.share && !navigator.clipboard;
    shareBtn.addEventListener("click", function () {
      var data = { title: shareBtn.getAttribute("data-titulo"), url: location.href.split("#")[0] };
      if (navigator.share) { navigator.share(data).catch(function () {}); return; }
      if (navigator.clipboard) {
        navigator.clipboard.writeText(data.url).then(function () {
          shareBtn.textContent = "Enlace copiado";
          setTimeout(function () { shareBtn.textContent = shareLabel; }, 2500);
        });
      }
    });
  }

  // ---------- ¿Es solo a mí? El navegador intenta conectarse al sitio; con mode "no-cors" la promesa
  // se cumple si el servidor respondió algo (cualquier código) y falla si no hubo conexión.
  var solo = document.querySelector("[data-solo]");
  if (solo && window.fetch && window.AbortController) {
    solo.hidden = false;
    var btn = solo.querySelector("[data-solo-probar]");
    var out = solo.querySelector("[data-solo-resultado]");
    var nombre = solo.getAttribute("data-nombre");
    var ours = solo.getAttribute("data-estado");
    var nUb = parseInt(solo.getAttribute("data-ubicaciones"), 10) || 0;
    var ubic = nUb === 1 ? "nuestra ubicación" : "nuestras " + nUb + " ubicaciones";
    var malo = ours === "caido" || ours === "problemas" || ours === "degradado";

    var probe = function (url, ms) {
      var ctrl = new AbortController();
      var t = setTimeout(function () { ctrl.abort(); }, ms);
      var t0 = performance.now();
      return fetch(url, { mode: "no-cors", cache: "no-store", credentials: "omit", redirect: "follow", signal: ctrl.signal })
        .then(function () { clearTimeout(t); return { ok: true, ms: Math.round(performance.now() - t0) }; },
              function (e) { clearTimeout(t); return { ok: false, timeout: e && e.name === "AbortError" }; });
    };

    btn.addEventListener("click", function () {
      var target = solo.getAttribute("data-url");
      if (!/^https:/i.test(target)) { out.textContent = "Este sitio no usa una conexión segura (https), así que no podemos probarlo desde tu navegador."; return; }
      btn.disabled = true;
      out.textContent = "Probando…";
      // Primero, ¿tienes internet? (pedimos algo pequeño a isdown)
      probe("/api/salud?_=" + Date.now(), 8000).then(function (me) {
        if (!me.ok) { out.textContent = "No pudimos conectarnos ni siquiera a isdown. Revisa tu conexión a internet o tu wifi."; return null; }
        var sep = target.indexOf("?") < 0 ? "?" : "&";
        return probe(target + sep + "_isdown=" + Date.now(), 12000);
      }).then(function (r) {
        if (!r) return;
        var msg;
        if (r.ok && !malo) {
          msg = nombre + " responde desde tu conexión (" + r.ms + " ms) y también desde " + ubic + ". Si igual te falla, puede ser una función específica (iniciar sesión, pagos), la app o tu dispositivo.";
        } else if (r.ok && malo) {
          msg = nombre + " responde desde tu conexión, pero detectamos problemas. Puede estar fallando solo en partes o para algunas personas.";
        } else if (!malo && ours !== "desconocido") {
          msg = (r.timeout ? nombre + " no respondió a tiempo" : "No pudimos conectarnos a " + nombre) + " desde tu conexión, pero desde " + ubic + " funciona. Probablemente es tu internet, tu wifi, tu operador o un bloqueo de tu red.";
        } else if (malo) {
          msg = "Tampoco carga desde tu conexión. No es tu internet: el problema parece ser de " + nombre + ".";
        } else {
          msg = (r.timeout ? nombre + " no respondió a tiempo" : "No pudimos conectarnos a " + nombre) + " desde tu conexión. Aún no tenemos mediciones propias para comparar.";
        }
        out.textContent = msg;
      }).then(function () { btn.disabled = false; btn.textContent = "Probar de nuevo"; });
    });
  }
})();

// ---------- RUM: una muestra anónima de la experiencia real, muestreada y sin cookies.
(function () {
  "use strict";
  var body = document.body;
  if (!body || body.getAttribute("data-rum") !== "1") return;
  if (navigator.doNotTrack === "1" || navigator.globalPrivacyControl) return;
  var tasa = parseFloat(body.getAttribute("data-rum-muestreo") || "0");
  if (!(tasa > 0) || Math.random() > tasa) return;

  var errores = 0, recursos = 0, lcp = null, cls = 0, inp = null, enviado = false;
  window.addEventListener("error", function (e) {
    if (e && e.target && e.target !== window) recursos++;
    else errores++;
  }, true);
  window.addEventListener("unhandledrejection", function () { errores++; });
  try {
    new PerformanceObserver(function (lista) {
      var e = lista.getEntries();
      if (e.length) lcp = e[e.length - 1].startTime;
    }).observe({ type: "largest-contentful-paint", buffered: true });
  } catch (e) { /* navegador sin LCP */ }
  try {
    new PerformanceObserver(function (lista) {
      lista.getEntries().forEach(function (e) { if (!e.hadRecentInput) cls += e.value; });
    }).observe({ type: "layout-shift", buffered: true });
  } catch (e) { /* navegador sin CLS */ }
  try {
    new PerformanceObserver(function (lista) {
      lista.getEntries().forEach(function (e) { inp = Math.max(inp || 0, e.duration); });
    }).observe({ type: "event", buffered: true, durationThreshold: 40 });
  } catch (e) { /* navegador sin INP */ }

  function entero(v) { return typeof v === "number" && isFinite(v) ? Math.round(v) : null; }
  function enviar() {
    if (enviado) return;
    enviado = true;
    var nav = performance.getEntriesByType && performance.getEntriesByType("navigation")[0];
    var payload = {
      site: body.getAttribute("data-rum-sitio") || "isdown",
      route: location.pathname.slice(0, 160) || "/",
      ttfb_ms: nav ? entero(nav.responseStart) : null,
      lcp_ms: entero(lcp),
      inp_ms: entero(inp),
      cls: Math.round(cls * 10000) / 10000,
      errores: errores,
      recursos_fallidos: recursos,
      dispositivo: matchMedia("(max-width: 640px)").matches ? "movil"
        : matchMedia("(max-width: 1024px)").matches ? "tablet" : "escritorio",
      conexion: (navigator.connection && navigator.connection.effectiveType) || ""
    };
    var texto = JSON.stringify(payload);
    if (navigator.sendBeacon) {
      try { navigator.sendBeacon("/api/rum", new Blob([texto], { type: "application/json" })); return; }
      catch (e) { /* usar fetch */ }
    }
    try {
      fetch("/api/rum", { method: "POST", body: texto, keepalive: true,
                          headers: { "Content-Type": "application/json" } }).catch(function () {});
    } catch (e) { /* sin red */ }
  }
  window.addEventListener("pagehide", enviar);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden") enviar();
  });
})();

// Tiempos relativos que avanzan solos («hace 3 min» → «hace 4 min»), con la misma regla que el servidor.
(function () {
  "use strict";
  function hace(iso) {
    var t = Date.parse(iso);
    if (!Number.isFinite(t)) return null;
    var m = Math.floor((Date.now() - t) / 60000);
    if (m < 1) return "hace menos de 1 min";
    if (m < 60) return "hace " + m + " min";
    var h = Math.floor(m / 60);
    return h < 48 ? "hace " + h + " h" : "hace " + Math.floor(h / 24) + " días";
  }
  function avanzar() {
    if (document.hidden) return;
    document.querySelectorAll("time[data-hace]").forEach(function (el) {
      var texto = hace(el.getAttribute("datetime"));
      if (texto && el.textContent !== texto) el.textContent = texto;
    });
  }
  setInterval(avanzar, 30000);
  document.addEventListener("visibilitychange", avanzar);

  // Menús «Más»: se cierran al tocar fuera o con Escape.
  var menus = document.querySelectorAll("[data-mas]");
  document.addEventListener("click", function (ev) { menus.forEach(function (m) { if (m.open && !m.contains(ev.target)) m.open = false; }); });
  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Escape") return;
    menus.forEach(function (m) { if (m.open) { m.open = false; var r = m.querySelector("summary"); if (r) r.focus(); } });
  });
})();
