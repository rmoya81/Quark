  // In the device's language (es, ca or en), naming the computer, and saying "turn on
  // Tailscale" when that's how it's reached (a ….ts.net name or a 100.64.0.0/10 address).
  // The title stays as it is: the phone app recognises this page by it.
  (function () {
    var host = location.hostname;
    var name = /^[0-9.]+$|:/.test(host) ? host : host.split(".")[0];
    var p = host.split(".").map(Number);
    var tailscale = /\.ts\.net$/.test(host) || (p.length === 4 && p[0] === 100 && p[1] >= 64 && p[1] <= 127);
    var words = {
      en: ["Quark isn't answering", "This device can't reach " + name + ".", "Check that " + name + " is on, with Quark running.",
           tailscale ? "Turn on Tailscale on this device." : "Check that this device is online, on the same network.",
           "This page tries again every 15 seconds.", "Try again"],
      es: ["Quark no responde", "Este dispositivo no llega a " + name + ".", "Comprueba que " + name + " está encendido y con Quark en marcha.",
           tailscale ? "Activa Tailscale en este dispositivo." : "Comprueba que este dispositivo tiene conexión, en la misma red.",
           "Esta página vuelve a probar cada 15 segundos.", "Reintentar"],
      ca: ["Quark no respon", "Aquest dispositiu no arriba a " + name + ".", "Comprova que " + name + " està engegat i amb Quark en marxa.",
           tailscale ? "Activa Tailscale en aquest dispositiu." : "Comprova que aquest dispositiu té connexió, a la mateixa xarxa.",
           "Aquesta pàgina torna a provar cada 15 segons.", "Torna-ho a provar"],
    };
    var lang = (localStorage.getItem("quark.lang") || navigator.language || "en").slice(0, 2);
    var w = words[lang] || words.en;
    document.documentElement.lang = words[lang] ? lang : "en";
    ["title", "lead", "on", "net", "again", "retry"].forEach(function (id, i) {
      document.getElementById(id).textContent = w[i];
    });
  })();
