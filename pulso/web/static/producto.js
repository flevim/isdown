// isdown: Mi radar, generador de widgets y eventos anónimos. Sin dependencias ni cookies.
// Los favoritos viven solo en este navegador (localStorage "isdown:fijados"), igual que el botón «Fijar».
(function () {
  "use strict";
  var KEY = "isdown:fijados";
  var SLUG = /^[a-z0-9][a-z0-9-]{0,79}$/;

  // ---------- almacenamiento tolerante a datos corruptos o manipulados
  function leer() {
    var max = 30;
    try {
      var v = JSON.parse(localStorage.getItem(KEY) || "[]");
      if (!Array.isArray(v)) return [];
      var vistos = {};
      return v.filter(function (p) {
        var ok = p && typeof p.slug === "string" && SLUG.test(p.slug) && !vistos[p.slug];
        if (ok) vistos[p.slug] = true;
        return ok;
      }).slice(0, max).map(function (p) {
        return { slug: p.slug, nombre: typeof p.nombre === "string" ? p.nombre.slice(0, 120) : p.slug };
      });
    } catch (e) { return []; }
  }
  function guardar(lista) { try { localStorage.setItem(KEY, JSON.stringify(lista.slice(0, 30))); } catch (e) { /* modo privado */ } }

  function evento(nombre, clave) {
    try {
      fetch("/api/eventos", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ evento: nombre, clave: clave || "" }) }).catch(function () {});
    } catch (e) { /* sin red: no importa */ }
  }
  window.isdownEvento = evento;

  function el(tag, cls, texto) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (texto != null) n.textContent = texto;
    return n;
  }

  function hace(iso) {
    if (!iso) return "";
    var s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
    if (s < 60) return "hace menos de 1 min";
    if (s < 3600) return "hace " + Math.round(s / 60) + " min";
    if (s < 172800) return "hace " + Math.round(s / 3600) + " h";
    return "hace " + Math.round(s / 86400) + " días";
  }

  // ---------- buscador reutilizable (sugerencias de /api/buscar)
  function buscador(input, lista, alElegir) {
    var timer = null, items = [], activo = -1;
    function cerrar() { lista.hidden = true; input.setAttribute("aria-expanded", "false"); activo = -1; }
    function marcar(i) { items.forEach(function (li, k) { li.setAttribute("aria-selected", k === i ? "true" : "false"); }); activo = i; }
    function pintar(res) {
      lista.textContent = "";
      items = res.map(function (r, i) {
        var li = el("li", "suggest__item row-" + r.estado);
        li.id = lista.id + "-" + i;
        li.setAttribute("role", "option");
        var b = el("a", "", null);
        b.href = "#";
        b.appendChild(el("span", "suggest__name", r.nombre));
        b.appendChild(el("span", "suggest__meta", r.categoria + " · " + r.pais));
        li.appendChild(b);
        li.addEventListener("mousedown", function (ev) { ev.preventDefault(); alElegir(r); cerrar(); input.value = ""; });
        lista.appendChild(li);
        return li;
      });
      lista.hidden = !items.length;
      input.setAttribute("aria-expanded", items.length ? "true" : "false");
    }
    input.addEventListener("input", function () {
      clearTimeout(timer);
      var q = input.value.trim();
      if (q.length < 2) { cerrar(); return; }
      timer = setTimeout(function () {
        fetch("/api/buscar?q=" + encodeURIComponent(q)).then(function (r) { return r.ok ? r.json() : { resultados: [] }; })
          .then(function (d) { pintar(d.resultados || []); }).catch(cerrar);
      }, 150);
    });
    input.addEventListener("keydown", function (ev) {
      if (lista.hidden || !items.length) return;
      if (ev.key === "ArrowDown") { ev.preventDefault(); marcar((activo + 1) % items.length); }
      else if (ev.key === "ArrowUp") { ev.preventDefault(); marcar(activo <= 0 ? items.length - 1 : activo - 1); }
      else if (ev.key === "Escape") { cerrar(); }
      else if (ev.key === "Enter" && activo >= 0) { ev.preventDefault(); items[activo].dispatchEvent(new MouseEvent("mousedown")); }
    });
    input.addEventListener("blur", function () { setTimeout(cerrar, 120); });
  }

  // ---------- Mi radar
  var radar = document.querySelector("[data-radar]");
  if (radar) {
    var listaEl = radar.querySelector("[data-radar-lista]");
    var vacio = radar.querySelector("[data-radar-vacio]");
    var resumenEl = radar.querySelector("[data-radar-resumen]");
    var errorEl = radar.querySelector("[data-radar-error]");
    var ultimo = {};

    var agregar = function (slug, nombre) {
      var lista = leer();
      if (lista.some(function (p) { return p.slug === slug; })) return;
      if (lista.length >= 30) { resumenEl.textContent = "Llegaste al máximo de 30 servicios."; return; }
      lista.push({ slug: slug, nombre: nombre });
      guardar(lista);
      evento("favorito_agregado", slug);
      cargar();
    };
    var quitar = function (slug) {
      guardar(leer().filter(function (p) { return p.slug !== slug; }));
      evento("favorito_eliminado", slug);
      pintar();
    };
    var mover = function (slug, delta) {
      var lista = leer(), i = lista.findIndex(function (p) { return p.slug === slug; }), j = i + delta;
      if (i < 0 || j < 0 || j >= lista.length) return;
      var x = lista[i]; lista[i] = lista[j]; lista[j] = x;
      guardar(lista);
      pintar();
      var b = listaEl.querySelector('[data-mover="' + slug + '"][data-delta="' + delta + '"]');
      if (b) b.focus();
    };

    var pintar = function () {
      var lista = leer();
      listaEl.textContent = "";
      vacio.hidden = lista.length > 0;
      var conteo = { incidente: 0, parcial: 0, sin_datos: 0 };
      lista.forEach(function (p, i) {
        var d = ultimo[p.slug];
        var cat = d ? d.categoria : "cargando";
        if (conteo[cat] != null) conteo[cat]++;
        var li = el("li", "radar__item radar__item--" + cat);
        var cab = el("div", "radar__cab");
        var a = el("a", "radar__nombre", d ? d.nombre : p.nombre);
        a.href = "/s/" + encodeURIComponent(p.slug);
        cab.appendChild(a);
        var est = el("span", "radar__estado", d ? d.resumen : (d === null ? "No encontrado" : "Cargando…"));
        cab.appendChild(est);
        li.appendChild(cab);
        if (d) {
          var info = el("p", "radar__info", null);
          if (d.incidente) {
            var ia = el("a", "", (d.incidente.alcance === "pagos" ? "Incidente en pagos" : "Incidente en el sitio") +
                                  " desde " + hace(d.incidente.desde).replace("hace ", "hace "));
            ia.href = "/incidentes/" + d.incidente.id;
            info.appendChild(ia);
            info.appendChild(document.createTextNode(" · "));
          }
          var ev = d.evidencia || {};
          info.appendChild(document.createTextNode(ev.ultima_medicion
            ? "Medido " + hace(ev.ultima_medicion) + " desde " + ev.redes_con_medicion_fresca + " de " + ev.redes_disponibles + " redes"
            : "Sin mediciones recientes"));
          li.appendChild(info);
          if (d.categoria !== "responde" && d.motivo) li.appendChild(el("p", "radar__motivo", d.motivo));
        }
        var acc = el("div", "radar__acciones", null);
        [["↑", -1, "Subir"], ["↓", 1, "Bajar"]].forEach(function (m) {
          var b = el("button", "btn btn--quiet", m[0]);
          b.type = "button";
          b.setAttribute("aria-label", m[2] + " " + p.nombre);
          b.setAttribute("data-mover", p.slug);
          b.setAttribute("data-delta", String(m[1]));
          b.disabled = (m[1] < 0 && i === 0) || (m[1] > 0 && i === lista.length - 1);
          b.addEventListener("click", function () { mover(p.slug, m[1]); });
          acc.appendChild(b);
        });
        var q = el("button", "btn btn--quiet", "Quitar");
        q.type = "button";
        q.setAttribute("aria-label", "Quitar " + p.nombre + " de mi radar");
        q.addEventListener("click", function () { quitar(p.slug); });
        acc.appendChild(q);
        li.appendChild(acc);
        listaEl.appendChild(li);
      });
      if (!lista.length) { resumenEl.textContent = ""; return; }
      var partes = [lista.length + (lista.length === 1 ? " servicio" : " servicios")];
      if (conteo.incidente) partes.push(conteo.incidente + " con incidente confirmado");
      if (conteo.parcial) partes.push(conteo.parcial + " con problemas parciales");
      if (conteo.sin_datos) partes.push(conteo.sin_datos + " sin datos suficientes");
      if (partes.length === 1) partes.push("ninguno con incidentes confirmados");
      resumenEl.textContent = partes.join(" · ");
    };

    var cargar = function () {
      var lista = leer();
      pintar();
      if (!lista.length) return;
      fetch("/api/radar?servicios=" + encodeURIComponent(lista.map(function (p) { return p.slug; }).join(",")),
            { headers: { "X-Isdown-Internal": "1" } })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (data) {
          errorEl.hidden = true;
          ultimo = {};
          data.servicios.forEach(function (s) { ultimo[s.slug] = s; });
          data.no_encontrados.forEach(function (s) { ultimo[s] = null; });
          // Actualiza nombres guardados (por si cambiaron en el catálogo).
          guardar(leer().map(function (p) { return ultimo[p.slug] ? { slug: p.slug, nombre: ultimo[p.slug].nombre } : p; }));
          pintar();
        })
        .catch(function () { errorEl.hidden = false; });
    };

    buscador(radar.querySelector("#radar-q"), radar.querySelector("#radar-sugerencias"),
             function (r) { agregar(r.slug, r.nombre); });
    radar.querySelectorAll("[data-radar-idea]").forEach(function (b) {
      b.addEventListener("click", function () { agregar(b.getAttribute("data-radar-idea"), b.getAttribute("data-nombre")); });
    });

    var alertas = radar.querySelector("[data-radar-alertas]");
    if (alertas) {
      var msg = radar.querySelector("[data-radar-alertas-msg]");
      alertas.addEventListener("click", function () {
        var slugs = leer().map(function (p) { return p.slug; });
        if (!slugs.length) { msg.textContent = "Primero agrega al menos un servicio."; return; }
        alertas.disabled = true;
        msg.textContent = "Preparando el enlace…";
        evento("alertas_vinculo_iniciado");
        fetch("/api/alertas/vinculo", { method: "POST", headers: { "Content-Type": "application/json" },
                                         body: JSON.stringify({ servicios: slugs }) })
          .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
          .then(function (x) {
            if (!x.ok) throw new Error((x.d.error && x.d.error.mensaje) || "error");
            msg.textContent = "Abriendo Telegram… Si no se abre, ";
            var a = el("a", "", "toca aquí");
            a.href = x.d.url; a.rel = "noopener";
            msg.appendChild(a);
            msg.appendChild(document.createTextNode(". El enlace vence en 15 minutos."));
            window.location.href = x.d.url;
          })
          .catch(function (e) { msg.textContent = "No pudimos crear el enlace: " + e.message; })
          .then(function () { alertas.disabled = false; });
      });
    }

    // Personas que vuelven, sin identificarlas: solo se compara con la fecha guardada en este navegador.
    try {
      var hoy = new Date().toISOString().slice(0, 10);
      var antes = localStorage.getItem("isdown:radar:dia");
      if (leer().length) evento(antes && antes !== hoy ? "radar_retorno" : "radar_visto");
      localStorage.setItem("isdown:radar:dia", hoy);
    } catch (e) { /* sin almacenamiento */ }

    cargar();
    setInterval(function () { if (!document.hidden) cargar(); }, 60000);
  }

  // ---------- generador de widgets: arma la dirección del widget con todas las opciones
  var gen = document.querySelector("[data-generador]");
  if (gen) {
    var base = gen.getAttribute("data-public");
    var maxRadar = Number(gen.getAttribute("data-max-radar")) || 8;
    var form = gen.querySelector("[data-w-form]");
    var vista = gen.querySelector("[data-w-vista]");
    var codigo = gen.querySelector("[data-w-codigo]");
    var tamanoEl = gen.querySelector("[data-w-tamano]");
    var elegidoEl = gen.querySelector("[data-w-elegido] strong");
    var copiado = gen.querySelector("[data-w-copiado]");
    var colorPropio = gen.querySelector("[data-w-acento]");
    var stackEl = gen.querySelector("[data-w-stack]");
    var lienzo = gen.querySelector("[data-w-lienzo]");
    // Tamaño recomendado en «normal»; se escala con el tamaño elegido.
    var TAM = { senal: [380, 312], compacto: [360, 128], radar: [380, 400], pagos: [420, 324], aviso: [720, 104] };
    var ESCALA = { s: 0.88, m: 1, l: 1.14 };
    var DEFECTOS = { tema: "auto", fondo: "solido", marco: "esquinas", esquinas: "rectas", tamano: "m", letra: "geologica" };
    var elegido = { slug: "transbank", nombre: "Transbank / Webpay" };
    var stack = [{ slug: "transbank", nombre: "Transbank / Webpay" }, { slug: "mercado-pago", nombre: "Mercado Pago" },
                 { slug: "khipu", nombre: "Khipu" }, { slug: "cloudflare", nombre: "Cloudflare" }];
    var params = new URLSearchParams(location.search);
    if (SLUG.test(params.get("servicio") || "")) elegido = { slug: params.get("servicio"), nombre: params.get("servicio") };

    var valor = function (n) { var x = form.querySelector("input[name=\"" + n + "\"]:checked"); return x ? x.value : ""; };
    var marcados = function (n) {
      return Array.from(form.querySelectorAll("input[name=\"" + n + "\"]:checked")).map(function (x) { return x.value; });
    };
    var escapar = function (t) {
      return String(t).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    };

    function pintarStack() {
      stackEl.textContent = "";
      stack.forEach(function (s, i) {
        var li = el("li", "wg-elegido");
        li.appendChild(el("span", "", s.nombre));
        var quitar = el("button", "btn btn--quiet", "Quitar");
        quitar.type = "button";
        quitar.setAttribute("aria-label", "Quitar " + s.nombre);
        quitar.addEventListener("click", function () { stack.splice(i, 1); pintarStack(); actualizar(); });
        li.appendChild(quitar);
        stackEl.appendChild(li);
      });
    }

    function actualizar() {
      var tipo = valor("tipo");
      gen.querySelectorAll("[data-w-para]").forEach(function (n) {
        n.hidden = n.getAttribute("data-w-para").split(" ").indexOf(tipo) < 0;
      });
      var q = new URLSearchParams();
      var ruta, titulo;
      if (tipo === "senal" || tipo === "compacto") {
        ruta = "/embed/" + encodeURIComponent(elegido.slug); q.set("v", tipo); titulo = "Estado de " + elegido.nombre;
      } else if (tipo === "radar") {
        ruta = "/embed/radar"; q.set("servicios", stack.map(function (s) { return s.slug; }).join(","));
        var t = form.querySelector("#w-titulo").value.trim();
        if (t) q.set("titulo", t);
        titulo = t || "Servicios que usamos";
      } else if (tipo === "pagos") {
        ruta = "/embed/pagos"; titulo = "Estado de pagos en Chile";
      } else {
        ruta = "/embed/aviso"; titulo = "Aviso de pagos";
        var pas = marcados("pasarela");
        if (pas.length && pas.length < 3) q.set("servicios", pas.join(","));
        if (valor("vacio") === "linea") q.set("vacio", "linea");
      }
      Object.keys(DEFECTOS).forEach(function (k) { var v = valor(k); if (v && v !== DEFECTOS[k]) q.set(k, v); });
      var acento = valor("acento") === "propio" ? colorPropio.value.replace("#", "") : valor("acento");
      if (acento && acento.toLowerCase() !== "3b74ff") q.set("acento", acento.toLowerCase());
      var visibles = Array.from(form.querySelectorAll("input[name=\"mostrar\"]")).filter(function (x) { return !x.closest("[hidden]"); });
      var ocultos = visibles.filter(function (x) { return !x.checked; }).map(function (x) { return x.value; });
      if (ocultos.length) q.set("sin", ocultos.join(","));
      var url = ruta + (q.toString() ? "?" + q.toString().replace(/%2C/gi, ",") : "");
      var esc = ESCALA[valor("tamano")] || 1;
      var w = Math.round(TAM[tipo][0] * esc), h = Math.round(TAM[tipo][1] * esc);
      if (tipo === "senal" && ocultos.indexOf("corte") >= 0) h -= Math.round(64 * esc);
      if (tipo === "radar" && stack.length < 2) h = Math.round(h * 0.85);
      var disponible = Math.max(240, lienzo.clientWidth - 32);
      vista.src = url;
      vista.width = tipo === "aviso" ? disponible : Math.min(w, disponible);
      vista.height = h;
      vista.title = titulo;
      if (elegidoEl) elegidoEl.textContent = elegido.nombre;
      tamanoEl.textContent = (tipo === "aviso" ? "Ancho: el de tu contenedor" : "Ancho recomendado: " + w + " px") + ". Alto: " + h + " px.";
      // En el código, la dirección va tal cual (con & y comas), como la lee una persona; solo se protegen las comillas.
      codigo.value = "<iframe\n  src=\"" + (base + url).replace(/"/g, "%22") + "\"\n  title=\"" + escapar(titulo) + "\"\n  loading=\"lazy\"\n  width=\"" +
        (tipo === "aviso" ? "100%" : w) + "\"\n  height=\"" + h + "\"\n  style=\"border:0;max-width:100%\">\n</iframe>";
    }

    form.addEventListener("submit", function (ev) { ev.preventDefault(); });
    form.addEventListener("change", function () { actualizar(); evento("widget_generado", valor("tipo")); });
    colorPropio.addEventListener("input", function () {
      form.querySelector("input[name=\"acento\"][value=\"propio\"]").checked = true;
      actualizar();
    });
    form.querySelector("#w-titulo").addEventListener("input", actualizar);
    buscador(gen.querySelector("#w-q"), gen.querySelector("#w-sugerencias"), function (r) {
      elegido = { slug: r.slug, nombre: r.nombre };
      actualizar();
      evento("widget_generado", valor("tipo"));
    });
    buscador(gen.querySelector("#w-q-radar"), gen.querySelector("#w-sugerencias-radar"), function (r) {
      if (stack.length >= maxRadar || stack.some(function (s) { return s.slug === r.slug; })) return;
      stack.push({ slug: r.slug, nombre: r.nombre });
      pintarStack();
      actualizar();
    });
    gen.querySelector("[data-w-copiar]").addEventListener("click", function () {
      var hecho = function () {
        copiado.textContent = "Código copiado.";
        evento("widget_copiado", valor("tipo"));
        setTimeout(function () { copiado.textContent = ""; }, 3000);
      };
      if (navigator.clipboard) navigator.clipboard.writeText(codigo.value).then(hecho, function () { codigo.select(); });
      else { codigo.select(); try { document.execCommand("copy"); hecho(); } catch (e) { /* selección manual */ } }
    });
    pintarStack();
    actualizar();
    var espera = null;
    window.addEventListener("resize", function () { clearTimeout(espera); espera = setTimeout(actualizar, 150); });
    // Si se llegó desde una ficha (?servicio=slug), trae el nombre real para el título del widget.
    if (params.get("servicio")) {
      fetch("/api/servicios/" + encodeURIComponent(elegido.slug)).then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { if (d && d.slug === elegido.slug) { elegido.nombre = d.nombre; actualizar(); } })
        .catch(function () {});
    }
  }

  // ---------- documentación de la API
  if (document.querySelector("[data-docs-api]")) evento("docs_api_visita");
})();
