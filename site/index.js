// 1. Color scheme toggle (system default -> literal opposite override; revert removes stored override)
(() => {
  const meta = document.querySelector('meta[name="color-scheme"]');
  const toggleBtn = document.getElementById('themeToggle');
  const mediaDark = window.matchMedia('(prefers-color-scheme: dark)');

  function getStored() {
    try {
      const val = localStorage.getItem('color-scheme');
      return val === 'light' || val === 'dark' ? val : null;
    } catch {
      return null;
    }
  }

  function getSystemScheme() {
    return mediaDark.matches ? 'dark' : 'light';
  }

  function applyScheme(stored) {
    meta.content = stored ?? 'light dark';
  }

  toggleBtn.addEventListener('click', () => {
    const currentRendered = getStored() ?? getSystemScheme();
    const target = currentRendered === 'dark' ? 'light' : 'dark';
    const system = getSystemScheme();

    try {
      if (target === system) {
        localStorage.removeItem('color-scheme');
        applyScheme(null);
      } else {
        localStorage.setItem('color-scheme', target);
        applyScheme(target);
      }
    } catch {
      applyScheme(target === system ? null : target);
    }
  });

  window.addEventListener('storage', (event) => {
    if (event.key === 'color-scheme') {
      applyScheme(event.newValue === 'light' || event.newValue === 'dark' ? event.newValue : null);
    }
  });
})();

// 2. Declarative Copy Buttons (Invoker Commands + click fallback + Async Clipboard API)
(() => {
  const timers = new WeakMap();
  let lastMessage = '';

  function legacyCopy(text) {
    const previousFocus = document.activeElement;
    const field = Object.assign(document.createElement('textarea'), { value: text });
    field.setAttribute('readonly', '');
    field.style.cssText = 'position:fixed;inset-block-start:0;opacity:0';
    document.body.append(field);
    field.select();
    try {
      return document.execCommand('copy');
    } finally {
      field.remove();
      previousFocus?.focus({ preventScroll: true });
    }
  }

  function report(button, ok) {
    const tip = button.nextElementSibling;
    clearTimeout(timers.get(button));
    button.removeAttribute('data-copied');
    button.removeAttribute('data-failed');

    let message = ok ? 'Copied' : 'Copy failed';
    if (message === lastMessage) message += '\u00A0';
    lastMessage = message;

    tip.textContent = '';
    void button.offsetWidth;
    button.setAttribute(ok ? 'data-copied' : 'data-failed', '');
    requestAnimationFrame(() => {
      tip.textContent = message;
    });

    timers.set(button, setTimeout(() => {
      button.removeAttribute('data-copied');
      button.removeAttribute('data-failed');
      tip.textContent = '';
    }, 2000));
  }

  async function copyTarget(button, target) {
    const text = target.matches('input, textarea') ? target.value : target.innerText.trim();
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      report(button, true);
    } catch {
      try {
        if (!legacyCopy(text)) throw new Error('Copy failed');
        report(button, true);
      } catch {
        report(button, false);
      }
    }
  }

  if ('CommandEvent' in window) {
    document.addEventListener('command', (event) => {
      if (event.command === '--copy' && event.target) {
        copyTarget(event.source, event.target);
      }
    }, true);
  } else {
    document.addEventListener('click', (event) => {
      if (event.defaultPrevented) return;
      const button = event.target.closest('button[command="--copy"]');
      if (!button) return;
      const target = document.getElementById(button.getAttribute('commandfor'));
      if (target) copyTarget(button, target);
    });
  }
})();

// 3. Verified Walkthrough Sandbox (real examples from docs/example-walkthrough.md)
(() => {
  const SCENARIOS = {
    df44: {
      shortcode: 'Df44o7WhunQ',
      rawUrl: 'https://www.instagram.com/p/Df44o7WhunQ/?hl=tr',
      canonicalUrl: 'https://www.instagram.com/reel/Df44o7WhunQ/',
      stage1: { badge: 'EXECUTED', active: true, text: 'Caption length exceeds min_caption_chars (150). Creator: Atalay KARAHAN (@krhnatalay).' },
      stage2: { badge: 'SKIPPED', active: false, text: 'Skipped because Stage 1 caption met the text threshold.' },
      stage3: { badge: 'SKIPPED', active: false, text: 'Skipped because Stage 1 caption met the text threshold.' },
      outputPath: 'sources/reels/Df44o7WhunQ.json (verified extraction output)',
      outputContent: JSON.stringify({
        shortcode: 'Df44o7WhunQ',
        url: 'https://www.instagram.com/p/Df44o7WhunQ/?hl=tr',
        creator: 'Atalay KARAHAN',
        title: 'Video by krhnatalay',
        caption: 'Claude limitin bitiyorsa bu 2 skill\u2019i kur: RTK ve Caveman. 20 dolarl\u0131k abonelik su gibi bitiyorsa ikisini Claude Code\u2019a ekle, token harcamas\u0131n\u0131 azalts\u0131n.\n\nYay\u0131n\u0131n tamam\u0131 YouTube\u2019da: @krhnatalay\n\n#claude #claudecode #yapayzeka #yaz\u0131l\u0131m',
        upload_date: '20261118',
        steps_used: ['metadata'],
        warnings: []
      }, null, 2)
    },
    df2j: {
      shortcode: 'Df2jr_RN9gb',
      rawUrl: 'https://www.instagram.com/p/Df2jr_RN9gb/?hl=tr',
      canonicalUrl: 'https://www.instagram.com/reel/Df2jr_RN9gb/',
      stage1: { badge: 'EXECUTED', active: true, text: 'Caption is 35 chars ("juri yaz sana baglantiyi gondereyim") < 150. Creator: Ahmet Demirci (@ahmetbuilder).' },
      stage2: { badge: 'TRIGGERED', active: true, text: 'Downloads audio to temp dir and transcribes speech via Whisper.' },
      stage3: { badge: 'CONDITIONAL', active: true, text: 'Runs Gemini 2.5 Flash on 4 frames if transcript remains under 40 chars.' },
      outputPath: 'sources/reels/Df2jr_RN9gb.json (Stage 1 verified payload)',
      outputContent: JSON.stringify({
        shortcode: 'Df2jr_RN9gb',
        url: 'https://www.instagram.com/p/Df2jr_RN9gb/?hl=tr',
        creator: 'Ahmet Demirci',
        title: 'Video by ahmetbuilder',
        caption: 'juri yaz sana ba\u011flant\u0131y\u0131 g\u00f6ndereyim',
        upload_date: '20261117',
        steps_used: ['metadata'],
        warnings: []
      }, null, 2)
    },
    ddyn: {
      shortcode: 'DdYn6ekug5W',
      rawUrl: 'https://www.instagram.com/p/DdYn6ekug5W/?hl=tr',
      canonicalUrl: 'https://www.instagram.com/reel/DdYn6ekug5W/',
      stage1: { badge: 'EXECUTED', active: true, text: 'Caption is 85 chars (< 150) and omits repository name. Creator: Bart\u0131n Taha Bak\u0131c\u0131 (@beathabest.tech).' },
      stage2: { badge: 'TRIGGERED', active: true, text: 'Extracts spoken repository name and prompt details via Whisper.' },
      stage3: { badge: 'BYPASSED', active: false, text: 'Skipped once spoken transcript meets min_transcript_chars (40).' },
      outputPath: 'sources/reels/DdYn6ekug5W.json (Stage 1 verified payload)',
      outputContent: JSON.stringify({
        shortcode: 'DdYn6ekug5W',
        url: 'https://www.instagram.com/p/DdYn6ekug5W/?hl=tr',
        creator: 'Bart\u0131n Taha Bak\u0131c\u0131',
        title: 'Video by beathabest.tech',
        caption: 'Bir T\u00fcrk\u2019\u00fcn 170 bin y\u0131ld\u0131zl\u0131 reposu: 2169 haz\u0131r promt! #ai #github #chatgpt #developer',
        upload_date: '20260917',
        steps_used: ['metadata'],
        warnings: []
      }, null, 2)
    },
    dgnt: {
      shortcode: 'DgNTHLDg9X5',
      rawUrl: 'https://www.instagram.com/p/DgNTHLDg9X5/?hl=tr',
      canonicalUrl: 'https://www.instagram.com/reel/DgNTHLDg9X5/',
      stage1: { badge: 'EXECUTED', active: true, text: 'Caption is 438 chars (>= 150). Creator: Copy Paste AI | Tested Prompts (@ai.copypaste).' },
      stage2: { badge: 'BYPASSED', active: false, text: 'Skipped because caption already meets min_caption_chars.' },
      stage3: { badge: 'BYPASSED', active: false, text: 'Skipped; no audio or frame download needed.' },
      outputPath: 'sources/reels/DgNTHLDg9X5.json (verified Groq synthesis)',
      outputContent: JSON.stringify({
        shortcode: 'DgNTHLDg9X5',
        url: 'https://www.instagram.com/p/DgNTHLDg9X5/?hl=tr',
        creator: 'Copy Paste AI | Tested Prompts',
        title: 'Video by ai.copypaste',
        upload_date: '20261126',
        steps_used: ['metadata'],
        warnings: [],
        synthesis_metrics: {
          provider: 'groq',
          model: 'openai/gpt-oss-120b',
          prompt_tokens: 1258,
          completion_tokens: 704,
          total_tokens: 1962,
          retries: 0
        }
      }, null, 2)
    },
    ytvp: {
      shortcode: 'yt_VpW4T7e34EI',
      rawUrl: 'https://www.youtube.com/shorts/VpW4T7e34EI',
      canonicalUrl: 'https://www.youtube.com/shorts/VpW4T7e34EI',
      stage1: { badge: 'EXECUTED', active: true, text: 'Empty caption; fetched Turkish ASR subtitles (1533 chars >= 150). Creator: Hurda Lab (72.0s).' },
      stage2: { badge: 'SKIPPED', active: false, text: 'Skipped because Stage 1 subtitles met the text threshold without downloading audio.' },
      stage3: { badge: 'SKIPPED', active: false, text: 'Skipped; no frame extraction needed.' },
      outputPath: 'sources/reels/yt_VpW4T7e34EI.json (verified Groq synthesis)',
      outputContent: JSON.stringify({
        shortcode: 'yt_VpW4T7e34EI',
        url: 'https://www.youtube.com/shorts/VpW4T7e34EI',
        creator: 'Hurda Lab',
        title: 'kart\u0131n kurumas\u0131n\u0131 bekliyorum   #electronic #arduino',
        duration: 72.0,
        upload_date: '20261030',
        transcript_source: 'subtitles',
        steps_used: ['metadata', 'subtitles'],
        warnings: [],
        note_path: 'learning/arduino-karti-bakim-onarim.md',
        synthesis_metrics: {
          provider: 'groq',
          model: 'openai/gpt-oss-120b',
          prompt_tokens: 1571,
          completion_tokens: 739,
          total_tokens: 2310,
          retries: 0
        }
      }, null, 2)
    },
    tt76: {
      shortcode: 'tt_7684682826159049991',
      rawUrl: 'https://www.tiktok.com/@kodkatman/video/7684682826159049991',
      canonicalUrl: 'https://www.tiktok.com/@_/video/7684682826159049991',
      stage1: { badge: 'EXECUTED', active: true, text: 'Caption is 69 chars (< 150) and subtitles are empty. Creator: kodkatman (29.0s).' },
      stage2: { badge: 'EXECUTED', active: true, text: 'Transcribed audio via Groq whisper-large-v3-turbo (383 chars Turkish transcript).' },
      stage3: { badge: 'SKIPPED', active: false, text: 'Skipped once spoken transcript met min_transcript_chars (40).' },
      outputPath: 'sources/reels/tt_7684682826159049991.json (verified Groq synthesis)',
      outputContent: JSON.stringify({
        shortcode: 'tt_7684682826159049991',
        url: 'https://www.tiktok.com/@_/video/7684682826159049991',
        creator: 'kodkatman',
        caption: 'ESP32 ile EMO Robot Yap\u0131yoruz 1. #robot #emo #kendinyap #esp32 #maker',
        duration: 29.0,
        upload_date: '20260912',
        transcript_source: 'groq',
        steps_used: ['metadata', 'whisper:groq'],
        warnings: [],
        note_path: 'projects/esp32-emo-robot-yapimi.md',
        synthesis_metrics: {
          provider: 'groq',
          model: 'openai/gpt-oss-120b',
          prompt_tokens: 1256,
          completion_tokens: 607,
          total_tokens: 1863,
          retries: 0
        }
      }, null, 2)
    }
  };

  const buttons = document.querySelectorAll('.scenario-btn');

  function selectScenario(key) {
    const s = SCENARIOS[key];
    document.getElementById('simShortcode').textContent = s.shortcode;
    document.getElementById('simRawUrl').textContent = s.rawUrl;
    document.getElementById('simCanonicalUrl').textContent = s.canonicalUrl;

    [1, 2, 3].forEach((n) => {
      const data = s[`stage${n}`];
      const card = document.getElementById(`traceStage${n}`);
      card.dataset.active = String(data.active);
      document.getElementById(`traceStage${n}Badge`).textContent = data.badge;
      document.getElementById(`traceStage${n}Text`).textContent = data.text;
    });

    document.getElementById('simOutputPath').textContent = s.outputPath;
    document.getElementById('simOutputContent').textContent = s.outputContent;

    buttons.forEach((btn) => {
      btn.setAttribute('aria-pressed', String(btn.dataset.scenario === key));
    });
  }

  buttons.forEach((btn) => {
    btn.addEventListener('click', () => selectScenario(btn.dataset.scenario));
  });

  selectScenario('df44');
})();

// 4. Accessible Tabbed Interface (roving tabindex, arrow keys, hidden="until-found", beforematch)
(() => {
  const tablist = document.querySelector('[role="tablist"]');
  const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
  const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'));

  function activateTab(tab, moveFocus = false) {
    const index = tabs.indexOf(tab);
    tabs.forEach((t, i) => {
      const selected = i === index;
      t.setAttribute('aria-selected', String(selected));
      t.tabIndex = selected ? 0 : -1;
      const panel = panels[i];
      if (selected) {
        panel.removeAttribute('hidden');
        panel.tabIndex = 0;
      } else {
        panel.setAttribute('hidden', 'until-found');
        panel.removeAttribute('tabindex');
      }
    });
    tab.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    if (moveFocus) tab.focus();
  }

  tabs.forEach((tab) => {
    tab.addEventListener('click', () => activateTab(tab, false));
  });

  tablist.addEventListener('keydown', (event) => {
    const current = tabs.indexOf(document.activeElement);
    if (current === -1) return;

    let next = null;
    if (event.key === 'ArrowRight') next = (current + 1) % tabs.length;
    else if (event.key === 'ArrowLeft') next = (current - 1 + tabs.length) % tabs.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = tabs.length - 1;

    if (next !== null) {
      event.preventDefault();
      activateTab(tabs[next], true);
    }
  });

  panels.forEach((panel, idx) => {
    panel.addEventListener('beforematch', () => activateTab(tabs[idx], false));
  });
})();

// 5. Client-side i18n (en, tr, fr, de, es). Headlines and calls to action only; body copy stays in English.
(() => {
  const I18N = {
    en: {
      'nav.how': 'How it works',
      'nav.evidence': 'Evidence',
      'nav.sandbox': 'Walkthroughs',
      'nav.interfaces': 'Interfaces',
      'nav.status': 'Status',
      'nav.docs': 'Docs',
      'hero.eyebrow': 'Open source · MIT · Local-first',
      'hero.title1': 'Your saved videos,',
      'hero.title2': 'finally worth saving.',
      'hero.lead': 'reels-wiki is a personal knowledge engine for the short videos you save and never watch again. It reads Instagram Reels, YouTube Shorts and TikToks, pulls out what was actually said and shown, and keeps it as structured, searchable knowledge on your own machine, with a trail back to the source.',
      'hero.ctaStart': 'Get started',
      'hero.ctaSandbox': 'See real walkthroughs',
      'hero.proof1': 'No hosted backend',
      'hero.proof2': 'Plain files in any folder',
      'hero.proof3': 'Obsidian optional',
      'hero.proof4': 'Runs fully local with Ollama',
      'hero.works': 'Works with what you already save',
      'value.kicker': 'Why it exists',
      'value.title': 'The best ideas you saw this year are buried in a feed.',
      'how.kicker': 'How it works',
      'how.title': 'Capture once. Extract carefully. Find it again.',
      'how.desc': 'Every entry point feeds the same local queue and pipeline. Paid models only run when cheaper signals are not enough.',
      'evidence.kicker': 'Evidence, not vibes',
      'evidence.title': 'Every claim can point back to the moment it came from.',
      'evidence.desc': 'reels-wiki stores what it extracted next to what it concluded. You can reprocess with a better model tomorrow without downloading anything again.',
      'sandbox.kicker': 'Verified walkthroughs',
      'sandbox.title': 'Trace real videos through the pipeline.',
      'sandbox.desc1': 'Six tested URLs from',
      'sandbox.desc2': '. See how each was normalized, which stages ran, and what was stored.',
      'interfaces.kicker': 'Interfaces',
      'interfaces.title': 'Use it from wherever you already work.',
      'interfaces.desc': 'One queue, one library, many doors. Pick a tab, or use the arrow keys.',
      'local.kicker': 'Local-first by design',
      'local.title': 'Your library lives on your disk. Full stop.',
      'local.desc': 'Fetching a new video needs the network. Everything after that can stay on your machine.',
      'integrations.kicker': 'Integrations',
      'integrations.title': 'Platform-agnostic core. Optional integrations.',
      'status.kicker': 'Honest status',
      'status.title': 'What ships today, and what does not yet.',
      'status.desc': 'We would rather undersell. This mirrors the',
      'quickstart.kicker': 'Quick start',
      'quickstart.title': 'From a saved video to a note in a few minutes.',
      'quickstart.desc1': 'Python 3.10 or newer. Install',
      'quickstart.desc2': 'if you want the audio and frame fallbacks.',
      'quickstart.step1': 'Install',
      'quickstart.step2': 'Set up',
      'quickstart.step3': 'Capture and process',
      'docs.kicker': 'Documentation',
      'docs.title': 'Go deeper.',
      'cta.title': 'Stop saving. Start knowing.',
      'cta.desc': 'Free and open source under the MIT license. Star the repo, open an issue, or send a pull request.',
      'cta.github': 'Star on GitHub',
      'cta.video': 'Watch the demo video',
      'copy.default': 'Copy',
      'copy.done': 'Copied',
    },
    tr: {
      'nav.how': 'Nasıl çalışır',
      'nav.evidence': 'Kanıt',
      'nav.sandbox': 'Örnekler',
      'nav.interfaces': 'Arayüzler',
      'nav.status': 'Durum',
      'nav.docs': 'Dokümanlar',
      'hero.eyebrow': 'Açık kaynak · MIT · Yerel öncelikli',
      'hero.title1': 'Kaydettiğin videolar,',
      'hero.title2': 'sonunda saklamaya değer.',
      'hero.lead': 'reels-wiki, kaydedip bir daha izlemediğin kısa videolar için kişisel bir bilgi motorudur. Instagram Reels, YouTube Shorts ve TikTok videolarını okur, gerçekten söylenen ve gösterilen bilgiyi çıkarır ve kaynağa giden izini koruyarak kendi bilgisayarında yapılandırılmış, aranabilir bilgi olarak saklar.',
      'hero.ctaStart': 'Başla',
      'hero.ctaSandbox': 'Gerçek örnekleri gör',
      'hero.proof1': 'Barındırılan sunucu yok',
      'hero.proof2': 'Herhangi bir klasörde düz dosyalar',
      'hero.proof3': 'Obsidian isteğe bağlı',
      'hero.proof4': 'Ollama ile tamamen yerel',
      'hero.works': 'Zaten kaydettiklerinle çalışır',
      'value.kicker': 'Neden var',
      'value.title': 'Bu yıl gördüğün en iyi fikirler bir akışın içinde kayboldu.',
      'how.kicker': 'Nasıl çalışır',
      'how.title': 'Bir kez yakala. Özenle çıkar. Yeniden bul.',
      'how.desc': 'Her giriş noktası aynı yerel kuyruğa ve akışa bağlanır. Ücretli modeller yalnızca daha ucuz sinyaller yetmediğinde çalışır.',
      'evidence.kicker': 'Tahmin değil, kanıt',
      'evidence.title': 'Her iddia geldiği ana geri işaret edebilir.',
      'evidence.desc': 'reels-wiki çıkardığı veriyi vardığı sonucun yanında saklar. Yarın daha iyi bir modelle, hiçbir şeyi yeniden indirmeden yeniden işleyebilirsin.',
      'sandbox.kicker': 'Doğrulanmış örnekler',
      'sandbox.title': 'Gerçek videoları akış boyunca izle.',
      'sandbox.desc1': 'Test edilmiş altı URL:',
      'sandbox.desc2': '. Her birinin nasıl normalize edildiğini, hangi aşamaların çalıştığını ve neyin saklandığını gör.',
      'interfaces.kicker': 'Arayüzler',
      'interfaces.title': 'Zaten çalıştığın yerden kullan.',
      'interfaces.desc': 'Tek kuyruk, tek kütüphane, birçok kapı. Bir sekme seç ya da ok tuşlarını kullan.',
      'local.kicker': 'Tasarımı gereği yerel',
      'local.title': 'Kütüphanen senin diskinde yaşar. Nokta.',
      'local.desc': 'Yeni bir videoyu almak ağ gerektirir. Sonrasındaki her şey bilgisayarında kalabilir.',
      'integrations.kicker': 'Entegrasyonlar',
      'integrations.title': 'Platformdan bağımsız çekirdek. İsteğe bağlı entegrasyonlar.',
      'status.kicker': 'Dürüst durum',
      'status.title': 'Bugün neler hazır, neler henüz değil.',
      'status.desc': 'Abartmaktansa eksik söylemeyi tercih ederiz. Bu bölüm şunu yansıtır:',
      'quickstart.kicker': 'Hızlı başlangıç',
      'quickstart.title': 'Kaydedilen videodan nota birkaç dakikada.',
      'quickstart.desc1': 'Python 3.10 veya üstü. Ses ve kare yedekleri için',
      'quickstart.desc2': 'kur.',
      'quickstart.step1': 'Kur',
      'quickstart.step2': 'Yapılandır',
      'quickstart.step3': 'Yakala ve işle',
      'docs.kicker': 'Dokümantasyon',
      'docs.title': 'Daha derine in.',
      'cta.title': 'Kaydetmeyi bırak. Bilmeye başla.',
      'cta.desc': 'MIT lisansıyla ücretsiz ve açık kaynak. Depoya yıldız ver, bir issue aç ya da pull request gönder.',
      'cta.github': 'GitHub’da yıldız ver',
      'cta.video': 'Tanıtım videosunu izle',
      'copy.default': 'Kopyala',
      'copy.done': 'Kopyalandı',
    },
    fr: {
      'nav.how': 'Fonctionnement',
      'nav.evidence': 'Preuves',
      'nav.sandbox': 'Exemples',
      'nav.interfaces': 'Interfaces',
      'nav.status': 'État',
      'nav.docs': 'Docs',
      'hero.eyebrow': 'Open source · MIT · Local d’abord',
      'hero.title1': 'Vos vidéos enregistrées,',
      'hero.title2': 'enfin utiles.',
      'hero.lead': 'reels-wiki est un moteur de connaissances personnel pour les vidéos courtes que vous enregistrez sans jamais les revoir. Il lit les Reels Instagram, les YouTube Shorts et les TikTok, extrait ce qui y est réellement dit et montré, et le conserve sur votre machine sous forme de connaissances structurées et consultables, avec un lien vers la source.',
      'hero.ctaStart': 'Commencer',
      'hero.ctaSandbox': 'Voir des exemples réels',
      'hero.proof1': 'Aucun serveur hébergé',
      'hero.proof2': 'Fichiers simples, dossier au choix',
      'hero.proof3': 'Obsidian facultatif',
      'hero.proof4': '100 % local avec Ollama',
      'hero.works': 'Fonctionne avec ce que vous enregistrez déjà',
      'value.kicker': 'Pourquoi',
      'value.title': 'Les meilleures idées de votre année sont enfouies dans un fil.',
      'how.kicker': 'Fonctionnement',
      'how.title': 'Capturez une fois. Extrayez avec soin. Retrouvez.',
      'how.desc': 'Chaque point d’entrée alimente la même file et le même pipeline locaux. Les modèles payants ne servent que si les signaux moins coûteux ne suffisent pas.',
      'evidence.kicker': 'Des preuves, pas des impressions',
      'evidence.title': 'Chaque affirmation peut renvoyer au moment d’où elle vient.',
      'evidence.desc': 'reels-wiki conserve ce qu’il a extrait à côté de ce qu’il en a conclu. Retraitez demain avec un meilleur modèle, sans rien retélécharger.',
      'sandbox.kicker': 'Exemples vérifiés',
      'sandbox.title': 'Suivez de vraies vidéos à travers le pipeline.',
      'sandbox.desc1': 'Six URL testées issues de',
      'sandbox.desc2': '. Voyez la normalisation, les étapes exécutées et ce qui a été stocké.',
      'interfaces.kicker': 'Interfaces',
      'interfaces.title': 'Utilisez-le là où vous travaillez déjà.',
      'interfaces.desc': 'Une file, une bibliothèque, plusieurs portes. Choisissez un onglet ou utilisez les flèches.',
      'local.kicker': 'Local par conception',
      'local.title': 'Votre bibliothèque vit sur votre disque. Point.',
      'local.desc': 'Récupérer une nouvelle vidéo nécessite le réseau. Tout le reste peut rester sur votre machine.',
      'integrations.kicker': 'Intégrations',
      'integrations.title': 'Un cœur indépendant de la plateforme. Des intégrations facultatives.',
      'status.kicker': 'État honnête',
      'status.title': 'Ce qui est disponible, et ce qui ne l’est pas encore.',
      'status.desc': 'Nous préférons en dire moins. Ceci reflète le',
      'quickstart.kicker': 'Démarrage rapide',
      'quickstart.title': 'D’une vidéo enregistrée à une note en quelques minutes.',
      'quickstart.desc1': 'Python 3.10 ou plus récent. Installez',
      'quickstart.desc2': 'pour les repli audio et images.',
      'quickstart.step1': 'Installer',
      'quickstart.step2': 'Configurer',
      'quickstart.step3': 'Capturer et traiter',
      'docs.kicker': 'Documentation',
      'docs.title': 'Aller plus loin.',
      'cta.title': 'Arrêtez d’enregistrer. Commencez à savoir.',
      'cta.desc': 'Gratuit et open source sous licence MIT. Ajoutez une étoile, ouvrez une issue ou proposez une pull request.',
      'cta.github': 'Étoile sur GitHub',
      'cta.video': 'Voir la vidéo de démo',
      'copy.default': 'Copier',
      'copy.done': 'Copié',
    },
    de: {
      'nav.how': 'So funktioniert’s',
      'nav.evidence': 'Belege',
      'nav.sandbox': 'Beispiele',
      'nav.interfaces': 'Schnittstellen',
      'nav.status': 'Status',
      'nav.docs': 'Doku',
      'hero.eyebrow': 'Open Source · MIT · Local-first',
      'hero.title1': 'Deine gespeicherten Videos,',
      'hero.title2': 'endlich wertvoll.',
      'hero.lead': 'reels-wiki ist eine persönliche Wissens-Engine für die kurzen Videos, die du speicherst und nie wieder ansiehst. Sie liest Instagram Reels, YouTube Shorts und TikToks, extrahiert, was tatsächlich gesagt und gezeigt wurde, und bewahrt es als strukturiertes, durchsuchbares Wissen auf deinem eigenen Rechner auf, mit einer Spur zurück zur Quelle.',
      'hero.ctaStart': 'Loslegen',
      'hero.ctaSandbox': 'Echte Beispiele ansehen',
      'hero.proof1': 'Kein gehostetes Backend',
      'hero.proof2': 'Einfache Dateien, beliebiger Ordner',
      'hero.proof3': 'Obsidian optional',
      'hero.proof4': 'Komplett lokal mit Ollama',
      'hero.works': 'Funktioniert mit dem, was du schon speicherst',
      'value.kicker': 'Warum',
      'value.title': 'Die besten Ideen dieses Jahres liegen begraben in einem Feed.',
      'how.kicker': 'So funktioniert’s',
      'how.title': 'Einmal erfassen. Sorgfältig extrahieren. Wiederfinden.',
      'how.desc': 'Jeder Einstieg speist dieselbe lokale Warteschlange und Pipeline. Kostenpflichtige Modelle laufen nur, wenn günstigere Signale nicht reichen.',
      'evidence.kicker': 'Belege statt Bauchgefühl',
      'evidence.title': 'Jede Aussage kann auf den Moment zeigen, aus dem sie stammt.',
      'evidence.desc': 'reels-wiki speichert das Extrahierte neben dem Ergebnis. Morgen mit einem besseren Modell neu verarbeiten, ohne erneut etwas herunterzuladen.',
      'sandbox.kicker': 'Geprüfte Beispiele',
      'sandbox.title': 'Verfolge echte Videos durch die Pipeline.',
      'sandbox.desc1': 'Sechs getestete URLs aus',
      'sandbox.desc2': '. Sieh, wie jede normalisiert wurde, welche Stufen liefen und was gespeichert wurde.',
      'interfaces.kicker': 'Schnittstellen',
      'interfaces.title': 'Nutze es dort, wo du ohnehin arbeitest.',
      'interfaces.desc': 'Eine Warteschlange, eine Bibliothek, viele Türen. Wähle einen Tab oder nutze die Pfeiltasten.',
      'local.kicker': 'Lokal by Design',
      'local.title': 'Deine Bibliothek lebt auf deiner Festplatte. Punkt.',
      'local.desc': 'Ein neues Video abzurufen braucht das Netz. Alles danach kann auf deinem Rechner bleiben.',
      'integrations.kicker': 'Integrationen',
      'integrations.title': 'Plattformunabhängiger Kern. Optionale Integrationen.',
      'status.kicker': 'Ehrlicher Status',
      'status.title': 'Was heute verfügbar ist, und was noch nicht.',
      'status.desc': 'Lieber untertreiben. Das spiegelt das',
      'quickstart.kicker': 'Schnellstart',
      'quickstart.title': 'Vom gespeicherten Video zur Notiz in wenigen Minuten.',
      'quickstart.desc1': 'Python 3.10 oder neuer. Installiere',
      'quickstart.desc2': 'für die Audio- und Frame-Fallbacks.',
      'quickstart.step1': 'Installieren',
      'quickstart.step2': 'Einrichten',
      'quickstart.step3': 'Erfassen und verarbeiten',
      'docs.kicker': 'Dokumentation',
      'docs.title': 'Tiefer einsteigen.',
      'cta.title': 'Nicht mehr nur speichern. Endlich wissen.',
      'cta.desc': 'Kostenlos und Open Source unter MIT-Lizenz. Gib einen Stern, eröffne ein Issue oder sende einen Pull Request.',
      'cta.github': 'Auf GitHub markieren',
      'cta.video': 'Demo-Video ansehen',
      'copy.default': 'Kopieren',
      'copy.done': 'Kopiert',
    },
    es: {
      'nav.how': 'Cómo funciona',
      'nav.evidence': 'Evidencia',
      'nav.sandbox': 'Ejemplos',
      'nav.interfaces': 'Interfaces',
      'nav.status': 'Estado',
      'nav.docs': 'Docs',
      'hero.eyebrow': 'Código abierto · MIT · Local primero',
      'hero.title1': 'Tus videos guardados,',
      'hero.title2': 'por fin valen la pena.',
      'hero.lead': 'reels-wiki es un motor de conocimiento personal para los videos cortos que guardas y nunca vuelves a ver. Lee Instagram Reels, YouTube Shorts y TikToks, extrae lo que realmente se dijo y se mostró, y lo conserva en tu propio equipo como conocimiento estructurado y buscable, con un rastro hasta la fuente.',
      'hero.ctaStart': 'Empezar',
      'hero.ctaSandbox': 'Ver ejemplos reales',
      'hero.proof1': 'Sin servidor alojado',
      'hero.proof2': 'Archivos simples en cualquier carpeta',
      'hero.proof3': 'Obsidian opcional',
      'hero.proof4': 'Totalmente local con Ollama',
      'hero.works': 'Funciona con lo que ya guardas',
      'value.kicker': 'Por qué existe',
      'value.title': 'Las mejores ideas que viste este año están enterradas en un feed.',
      'how.kicker': 'Cómo funciona',
      'how.title': 'Captura una vez. Extrae con cuidado. Encuéntralo otra vez.',
      'how.desc': 'Cada punto de entrada alimenta la misma cola y el mismo pipeline locales. Los modelos de pago solo se usan cuando las señales más baratas no bastan.',
      'evidence.kicker': 'Evidencia, no intuiciones',
      'evidence.title': 'Cada afirmación puede apuntar al momento del que salió.',
      'evidence.desc': 'reels-wiki guarda lo que extrajo junto a lo que concluyó. Puedes reprocesar mañana con un modelo mejor sin descargar nada de nuevo.',
      'sandbox.kicker': 'Ejemplos verificados',
      'sandbox.title': 'Sigue videos reales a través del pipeline.',
      'sandbox.desc1': 'Seis URL probadas de',
      'sandbox.desc2': '. Mira cómo se normalizó cada una, qué etapas se ejecutaron y qué se guardó.',
      'interfaces.kicker': 'Interfaces',
      'interfaces.title': 'Úsalo desde donde ya trabajas.',
      'interfaces.desc': 'Una cola, una biblioteca, muchas puertas. Elige una pestaña o usa las flechas.',
      'local.kicker': 'Local por diseño',
      'local.title': 'Tu biblioteca vive en tu disco. Punto.',
      'local.desc': 'Obtener un video nuevo requiere red. Todo lo demás puede quedarse en tu equipo.',
      'integrations.kicker': 'Integraciones',
      'integrations.title': 'Núcleo independiente de la plataforma. Integraciones opcionales.',
      'status.kicker': 'Estado honesto',
      'status.title': 'Lo que ya está disponible, y lo que aún no.',
      'status.desc': 'Preferimos quedarnos cortos. Esto refleja el',
      'quickstart.kicker': 'Inicio rápido',
      'quickstart.title': 'De un video guardado a una nota en pocos minutos.',
      'quickstart.desc1': 'Python 3.10 o superior. Instala',
      'quickstart.desc2': 'si quieres los respaldos de audio y fotogramas.',
      'quickstart.step1': 'Instalar',
      'quickstart.step2': 'Configurar',
      'quickstart.step3': 'Capturar y procesar',
      'docs.kicker': 'Documentación',
      'docs.title': 'Profundiza.',
      'cta.title': 'Deja de guardar. Empieza a saber.',
      'cta.desc': 'Gratis y de código abierto bajo licencia MIT. Dale una estrella, abre un issue o envía un pull request.',
      'cta.github': 'Estrella en GitHub',
      'cta.video': 'Ver el video de demo',
      'copy.default': 'Copiar',
      'copy.done': 'Copiado',
    },
  };

  const SUPPORTED = new Set(Object.keys(I18N));
  const select = document.getElementById('langSelect');
  if (!select) return;

  function detectInitialLang() {
    const param = new URLSearchParams(window.location.search).get('lang');
    if (param && SUPPORTED.has(param)) return param;
    try {
      const saved = localStorage.getItem('lang');
      if (saved && SUPPORTED.has(saved)) return saved;
    } catch {}
    const browser = (navigator.language || 'en').slice(0, 2).toLowerCase();
    return SUPPORTED.has(browser) ? browser : 'en';
  }

  function applyLang(lang) {
    const chosen = SUPPORTED.has(lang) ? lang : 'en';
    const dict = I18N[chosen];
    document.documentElement.lang = chosen;
    select.value = chosen;
    document.querySelectorAll('[data-i18n]').forEach((el) => {
      const key = el.getAttribute('data-i18n');
      if (key && Object.prototype.hasOwnProperty.call(dict, key)) {
        el.textContent = dict[key];
      }
    });
  }

  select.addEventListener('change', () => {
    const chosen = select.value;
    try {
      localStorage.setItem('lang', chosen);
    } catch {}
    applyLang(chosen);
  });

  window.addEventListener('storage', (event) => {
    if (event.key === 'lang' && event.newValue) {
      applyLang(event.newValue);
    }
  });

  applyLang(detectInitialLang());
})();

// 6. Header border on scroll and gentle reveal-on-scroll (skipped for reduced motion)
(() => {
  const header = document.querySelector('.site-header');
  if (header) {
    const onScroll = () => header.setAttribute('data-scrolled', String(window.scrollY > 8));
    onScroll();
    window.addEventListener('scroll', onScroll, { passive: true });
  }

  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches || !('IntersectionObserver' in window)) return;

  const targets = document.querySelectorAll('.step, .tile, .status-col, .value-card, .doc-card, .logo-grid li, .qs-card');
  if (!targets.length) return;
  document.documentElement.classList.add('js-reveal');
  const observer = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting) {
        entry.target.classList.add('is-visible');
        observer.unobserve(entry.target);
      }
    });
  }, { rootMargin: '0px 0px -8% 0px', threshold: 0.08 });
  targets.forEach((el, i) => {
    el.setAttribute('data-reveal', '');
    el.style.transitionDelay = `${(i % 4) * 60}ms`;
    observer.observe(el);
  });
})();
