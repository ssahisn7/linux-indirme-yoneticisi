"""English / Turkish UI strings. English is the source text; Turkish follows the system UI language
(or the "language" setting)."""
import json
import os

from .system import is_windows

_lang = None


def _detect():
    try:
        from . import paths
        with open(paths.data_dir() / "settings.json", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("language") in ("en", "tr"):
            return data["language"]
    except Exception:
        pass
    if not is_windows():   # locale variables, first one set wins
        lang = next((os.environ[k] for k in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(k)), "")
        return "tr" if lang.lower().startswith("tr") else "en"
    try:
        import ctypes
        lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        return "tr" if lang_id & 0x3FF == 0x1F else "en"   # LANG_TURKISH
    except Exception:
        return "en"


def language():
    global _lang
    if _lang is None:
        _lang = _detect()
    return _lang


def _(text):
    if language() == "tr":
        return TR.get(text, text)
    return text


_CATEGORIES = {"image": "Images", "music": "Music", "video": "Video", "apps": "Apps",
               "document": "Documents", "compressed": "Archives", "other": "Other"}


def category_label(cat):
    return _(_CATEGORIES.get(cat, "Other"))


TR = {
    "MB/s": "MB/sn",
    "Enter the speed in MB/s: 10 = 10 MB/s, 0.5 = half a MB/s. 0 = unlimited. This is the total for all downloads, not per connection. Press Enter to apply. Running direct downloads update immediately; yt-dlp gets the limit when it starts.":
        "Hızı MB/sn olarak yazın: 10 = 10 MB/sn, 0,5 = yarım MB/sn. 0 = sınırsız. Bu sınır bütün indirmelerin toplamıdır; bağlantı başına değildir. Uygulamak için Enter'a basın. Devam eden doğrudan indirmelere hemen, yt-dlp indirmelerine başlarken uygulanır.",
    "Instagram CDN link contains video without audio. Use the Reel or post page link.": "Instagram CDN bağlantısında ses yok. Reel veya gönderi sayfasının bağlantısını kullanın.",
    # Categories
    "Images": "Resimler",
    "Music": "Müzik",
    "Video": "Video",
    "Apps": "Uygulamalar",
    "Documents": "Belgeler",
    "Archives": "Arşivler",
    "Other": "Diğer",
    # States
    "Queued": "Sırada",
    "Waiting for disk space": "Disk dolu, bekliyor",
    "Disk space": "Disk alanı",
    "Stop new downloads below:": "Boş yer şunun altına düşünce yeni indirmeleri durdur:",
    "Start them again above:": "Boş yer şunun üstüne çıkınca yeniden başlat:",
    "Free space on the download folder's disk. Below the first value new downloads wait in line and the status bar says why; they start by themselves once free space is above the second.": "İndirme klasörünün bulunduğu diskteki boş yer. İlk değerin altında yeni indirmeler sırada bekler ve durum çubuğu nedenini yazar; boş yer ikinci değerin üstüne çıkınca kendiliğinden başlarlar.",
    "Not enough disk space": "Diskte yer kalmadı",
    "Disk space is back": "Diskte yer açıldı",
    "Waiting downloads are starting.": "Bekleyen indirmeler başlıyor.",
    "Connecting": "Bağlanıyor",
    "Downloading": "İndiriliyor",
    "Paused": "Duraklatıldı",
    "Completed": "Tamamlandı",
    "Error": "Hata",
    "Cancelled": "İptal edildi",
    # Tray / app
    "Open Linux Download Manager": "Linux Download Manager'ı Aç",
    "Add URL…": "Bağlantı Ekle…",
    "Resume All": "Tümünü Sürdür",
    "Pause All": "Tümünü Duraklat",
    "Settings": "Ayarlar",
    "Quit": "Çıkış",
    "Install the JavaScript runtime for YouTube?": "YouTube için JavaScript çalışma ortamı kurulsun mu?",
    "YouTube now requires yt-dlp to run JavaScript (deno) to unlock video streams. Without it, YouTube downloads may fail with errors such as “The page needs to be reloaded” or “n challenge solving failed”.\n\nLinux Download Manager can download deno (~45 MB) from its official GitHub releases and keep it in its own folder.":
        "YouTube artık video akışlarını açmak için yt-dlp'nin JavaScript (deno) çalıştırmasını gerektiriyor. Bu olmadan YouTube indirmeleri “The page needs to be reloaded” veya “n challenge solving failed” gibi hatalarla başarısız olabilir.\n\nLinux Download Manager deno'yu (~45 MB) resmi GitHub sürümlerinden indirip kendi klasöründe tutabilir.",
    "Install deno": "deno'yu Kur",
    "Not Now": "Şimdi Değil",
    "Don’t ask again": "Bir daha sorma",
    "To capture browser downloads, add the extension to your browser. Settings ▸ Browser walks you through it for Chrome, Edge, Brave, Opera, Opera GX and Firefox.\n\nTo download videos from web pages, install yt-dlp and ffmpeg in Settings ▸ Video.":
        "Tarayıcı indirmelerini yakalamak için eklentiyi tarayıcınıza ekleyin. Ayarlar ▸ Tarayıcı, Chrome, Edge, Brave, Opera, Opera GX ve Firefox için adım adım yol gösterir.\n\nWeb sayfalarından video indirmek için Ayarlar ▸ Video'dan yt-dlp ve ffmpeg'i kurun.",
    "Set Up Browser": "Tarayıcıyı Kur",
    "Later": "Sonra",
    "The app keeps running in the notification area. Right-click the icon to quit.":
        "Uygulama bildirim alanında çalışmaya devam ediyor. Çıkmak için simgeye sağ tıklayın.",
    "Download completed": "İndirme tamamlandı",
    "Could not move to the handoff folder": "Hedef klasöre taşınamadı",
    "The file stays where it was. Retry with “Move to handoff folder”.": "Dosya olduğu yerde kaldı. “Hedef klasöre taşı” ile yeniden deneyin.",
    "Move to handoff folder": "Hedef klasöre taşı",
    "Move completed videos to:": "Tamamlanan videoları şuraya taşı:",
    "Off (leave empty)": "Kapalı (boş bırakın)",
    "Download": "İndir",
    "Ignore": "Yoksay",
    "Download the copied link?": "Kopyalanan bağlantı indirilsin mi?",
    "Download {0} copied links?": "Kopyalanan {0} bağlantı indirilsin mi?",
    "Welcome to Linux Download Manager {0}": "Linux Download Manager {0}'e hoş geldiniz",
    "{0} active": "{0} etkin",
    # Engine
    "Too many redirects": "Çok fazla yönlendirme",
    "Server returned HTTP {0}": "Sunucu HTTP {0} döndürdü",
    "Download incomplete": "İndirme tamamlanamadı",
    "Connection closed early ({0}/{1} bytes)": "Bağlantı erken kapandı ({0}/{1} bayt)",
    "Segment {0} could not be completed": "{0}. parça tamamlanamadı",
    "Not started": "Başlatılmadı",
    "Stopped": "Durduruldu",
    "Listening on 127.0.0.1:{0}": "127.0.0.1:{0} dinleniyor",
    "Error: {0} (port {1} may be in use)": "Hata: {0} ({1} portu kullanımda olabilir)",
    "Fetching video information…": "Video bilgileri alınıyor…",
    "yt-dlp not found. Use “Install yt-dlp” in Settings ▸ Video.": "yt-dlp bulunamadı. Ayarlar ▸ Video'dan yt-dlp'yi kurun.",
    "Waiting for the JavaScript runtime (deno)…": "JavaScript çalışma ortamı (deno) bekleniyor…",
    "Installing deno…": "deno kuruluyor…",
    "→ The site rejected the signed-in request; retrying without cookies…": "→ Site oturum açılmış isteği reddetti; çerezsiz yeniden deneniyor…",
    "deno could not be installed: {0}": "deno kurulamadı: {0}",
    "Verifying…": "Doğrulanıyor…",
    "Could not fetch the checksum for verification.": "Doğrulama için sağlama toplamı alınamadı.",
    "Checksum mismatch; the download was discarded.": "Sağlama toplamı uyuşmuyor; indirilen dosya silindi.",
    "Downloading {0}…": "{0} indiriliyor…",
    "{0} installed.": "{0} kuruldu.",
    "Install failed: {0}": "Kurulum başarısız: {0}",
    "The downloaded yt-dlp binary could not be executed.": "İndirilen yt-dlp çalıştırılamadı.",
    "Another tool install is in progress.": "Başka bir araç kurulumu sürüyor.",
    "The {0} archive could not be unpacked.": "{0} arşivi açılamadı.",
    "The downloaded {0} binary could not be executed.": "İndirilen {0} çalıştırılamadı.",
    "Downloading…": "İndiriliyor…",
    "Merging video and audio (ffmpeg)…": "Video ve ses birleştiriliyor (ffmpeg)…",
    "Anime Sites": "Anime Siteleri",
    # Plain-language log (logview.py)
    "Show technical details": "Teknik ayrıntıları göster",
    "Error: {0}": "Hata: {0}",
    "Warning: {0}": "Uyarı: {0}",
    "yt-dlp is more than 3 months old; YouTube may stop working. Update it in Settings ▸ Video.":
        "yt-dlp 3 aydan eski; YouTube indirmeleri çalışmayabilir. Ayarlar ▸ Video'dan güncelleyin.",
    "YouTube's protection could not be solved; only some formats (or none) are available.":
        "YouTube'un koruması çözülemedi; görüntü/ses biçimlerinin bir kısmı (ya da hiçbiri) alınamıyor.",
    "yt-dlp is out of date, so YouTube could not be read. Update it in Settings ▸ Video (Install / Update) and try again.":
        "yt-dlp eski olduğu için YouTube videosu okunamadı. Ayarlar ▸ Video'dan yt-dlp'yi güncelleyin "
        "(Kur / Güncelle) ve yeniden deneyin.",
    "YouTube could not be read. Update yt-dlp and deno in Settings ▸ Video (Install / Update) and try again.":
        "YouTube videosu okunamadı. Ayarlar ▸ Video'dan yt-dlp ve deno'yu güncelleyin (Kur / Güncelle) "
        "ve yeniden deneyin.",
    "The site is not recognised; trying the general method.": "Site tanınmadı; genel yöntemle deneniyor.",
    "The address redirects elsewhere; following it.": "Adres başka bir yere yönlendiriyor; takip ediliyor.",
    "Reading the video page…": "Video sayfası okunuyor…",
    "Downloading audio…": "Ses indiriliyor…",
    "{0} parts": "{0} parça",
    "Merging video and audio into one file…": "Video ve ses tek dosyada birleştiriliyor…",
    "The file is already in the chosen format; no conversion needed.": "Dosya zaten seçilen biçimde; dönüştürmeye gerek yok.",
    "Converting the file to the chosen format…": "Dosya seçilen biçime dönüştürülüyor…",
    "Saved: {0}": "Kaydedildi: {0}",
    "Converting container (ffmpeg)…": "Kapsayıcı dönüştürülüyor (ffmpeg)…",
    "Extracting audio (ffmpeg)…": "Ses çıkarılıyor (ffmpeg)…",
    "File already downloaded": "Dosya zaten indirilmiş",
    "Downloading audio…": "Ses indiriliyor…",
    "Downloading video…": "Video indiriliyor…",
    "Selected: {0}": "Seçilen: {0}",
    "yt-dlp exited with code {0}": "yt-dlp {0} koduyla çıktı",
    "A video fragment was skipped; the file is not treated as complete.": "Bir video parçası atlandı; dosya tamamlanmış sayılmadı.",
    # Dialogs
    "Add Download": "İndirme Ekle",
    "Links (one per line):": "Bağlantılar (her satıra bir tane):",
    "File": "Dosya",
    "Video on page (yt-dlp)": "Sayfadaki video (yt-dlp)",
    "Connections:": "Bağlantı:",
    "Cancel": "İptal",
    "Address:": "Adres:",
    "Status:": "Durum:",
    "File size:": "Dosya boyutu:",
    "Downloaded:": "İndirilen:",
    "Speed:": "Hız:",
    "Time left:": "Kalan süre:",
    "Resume capability:": "Sürdürülebilir:",
    "Close this window when the download completes": "İndirme bitince bu pencereyi kapat",
    "Open": "Aç",
    "Show in Folder": "Klasörde Göster",
    "Connection": "Bağlantı",
    "Range": "Aralık",
    "Downloaded": "İndirilen",
    "Unknown": "Bilinmiyor",
    "Pause": "Duraklat",
    "Resume": "Sürdür",
    "Yes": "Evet",
    "No": "Hayır",
    # Main window
    "Search": "Ara",
    "Toolbar": "Araç çubuğu",
    "Add URL": "Bağlantı Ekle",
    "Add Video": "Video Ekle",
    "Remove": "Sil",
    "Clear Finished": "Bitenleri Temizle",
    "No active downloads": "Etkin indirme yok",
    "Details…": "Ayrıntılar…",
    "Copy Address": "Adresi Kopyala",
    "Remove from List": "Listeden Kaldır",
    "Remove and Delete File": "Kaldır ve Dosyayı Sil",
    "File name": "Dosya adı",
    "Size": "Boyut",
    "Status": "Durum",
    "Speed": "Hız",
    "Time left": "Kalan",
    "Added": "Eklenme",
    "All Downloads": "Tüm İndirmeler",
    "Unfinished": "Bitmemiş",
    "Remove {0} download(s) and move the files to the Recycle Bin?": "{0} indirme kaldırılıp dosyaları Geri Dönüşüm Kutusu'na taşınsın mı?",
    "{0} items": "{0} öğe",
    # Settings
    "General": "Genel",
    "File Types": "Dosya Türleri",
    "Browser": "Tarayıcı",
    "Close": "Kapat",
    "Choose…": "Seç…",
    "Download folder:": "İndirme klasörü:",
    "Sort into category subfolders (Video, Music, Documents…)": "Kategori alt klasörlerine ayır (Video, Müzik, Belgeler…)",
    "Connections per download:": "İndirme başına bağlantı:",
    "Simultaneous downloads:": "Aynı anda indirme:",
    "Season on full disk, check space every (min, 0 = off):": "Disk dolunca sezon yeri şu aralıkla kontrol etsin (dk, 0 = kapalı):",
    "Start downloads immediately": "İndirmeleri hemen başlat",
    "Show the download window when a download starts": "İndirme başlayınca indirme penceresini göster",
    "Close the download window when it completes": "İndirme bitince indirme penceresini kapat",
    "Notify when a download completes": "İndirme bitince bildirim göster",
    "Offer to download links copied to the clipboard": "Panoya kopyalanan bağlantıları indirmeyi öner",
    "Start with Windows (in the notification area)": "Windows açılınca başlat (bildirim alanında)",
    "When starting with Windows, stay hidden in the notification area": "Windows ile başlarken pencereyi açma, bildirim alanında beklesin",
    "Language:": "Dil:",
    "System": "Sistem",
    "The language change applies after restarting the app.": "Dil değişikliği uygulama yeniden başlatılınca geçerli olur.",
    "Downloads of these types are taken over from the browser and offered from the clipboard.":
        "Bu türdeki indirmeler tarayıcıdan devralınır ve panodan önerilir.",
    "Other extensions (comma separated):": "Diğer uzantılar (virgülle ayırın):",
    "Quality:": "Kalite:",
    "Best available": "En iyisi",
    "Audio only (M4A)": "Yalnızca ses (M4A)",
    "Audio only (MP3)": "Yalnızca ses (MP3)",
    "Container:": "Kapsayıcı:",
    "Original": "Orijinal",
    "optional, e.g. bv*+ba/b": "isteğe bağlı, ör. bv*+ba/b",
    "Custom yt-dlp format (-f):": "Özel yt-dlp biçimi (-f):",
    "automatic": "otomatik",
    "yt-dlp path:": "yt-dlp yolu:",
    "Tools": "Araçlar",
    "downloads videos from web pages": "web sayfalarından video indirir",
    "merges video and audio, converts containers": "video ve sesi birleştirir, kapsayıcı dönüştürür",
    "needed by yt-dlp for YouTube": "yt-dlp'nin YouTube için ihtiyacı var",
    "processes media inside the browser extension": "tarayıcı eklentisinde medyayı işler",
    "Browser setup": "Tarayıcı kurulumu",
    "Choose this engine in the extension's “Download as…” menu; desktop video downloads still use yt-dlp and ffmpeg.":
        "Bu motoru eklentideki “Farklı indir…” menüsünden seçin; masaüstü video indirmeleri yt-dlp ve ffmpeg kullanır.",
    "Prepared in extension": "Eklentide hazır",
    "Prepare the browser extension": "Tarayıcı eklentisini hazırlayın",
    "Install / Update": "Kur / Güncelle",
    "Not installed": "Kurulu değil",
    "Don't ask to install deno for YouTube": "YouTube için deno kurmayı sorma",
    "Bridge port:": "Köprü portu:",
    "Bridge:": "Köprü:",
    "(not found)": "(bulunamadı)",
    "Click “Install permanent add-on” and allow it in Firefox. It stays after a restart and updates itself.\nIf Firefox only downloads the file: about:addons ▸ gear ▸ Install Add-on From File….\nThe other buttons are for a temporary test copy, which Firefox removes when it quits.":
        "“Kalıcı eklentiyi kur” düğmesine basıp Firefox'ta izin verin. Yeniden başlatınca silinmez, kendini günceller.\nFirefox dosyayı yalnız indirirse: about:addons ▸ dişli ▸ Dosyadan eklenti kur…\nDiğer düğmeler, Firefox kapanınca silinen geçici deneme kopyası içindir.",
    "Install permanent add-on": "Kalıcı eklentiyi kur",
    "Firefox could not be opened.": "Firefox açılamadı.",
    "The server sent a web page instead of the file. Open the link in the browser and start the download there.":
        "Sunucu dosya yerine bir web sayfası gönderdi. Bağlantıyı tarayıcıda açıp indirmeyi oradan başlatın.",
    "1. “Prepare files” copies the extension to a folder and opens it.\n2. “Open extensions page” opens {0}.\n3. Turn on “Developer mode”, click “Load unpacked” and choose the opened folder.":
        "1. “Dosyaları hazırla” eklentiyi bir klasöre kopyalar ve klasörü açar.\n2. “Eklentiler sayfasını aç” {0} adresini açar.\n3. “Geliştirici modu”nu açın, “Paketlenmemiş öğe yükle”ye tıklayın ve açılan klasörü seçin.",
    "Prepare files": "Dosyaları hazırla",
    "Open Firefox": "Firefox'u aç",
    "Open extensions page": "Eklentiler sayfasını aç",
    "Copy address": "Adresi kopyala",
    "The browser does not allow other programs to open {0} directly. The address is on the clipboard: click the browser's address bar, press Ctrl+V and Enter.":
        "Tarayıcı, {0} adresinin başka programlarca doğrudan açılmasına izin vermiyor. Adres panoya kopyalandı: tarayıcının adres çubuğuna tıklayıp Ctrl+V ve Enter'a basın.",
    "Extension connected": "Eklenti bağlı",
    "Files prepared — waiting for the extension": "Dosyalar hazır — eklenti bekleniyor",
    "Not set up": "Kurulmadı",
    "Downloading video and audio ({0} connections each)…": "Video ve ses indiriliyor (her biri {0} bağlantı)…",
    "Downloading ({0} connections)…": "İndiriliyor ({0} bağlantı)…",
    "→ Multi-connection download not possible; using yt-dlp directly…": "→ Çok bağlantılı indirme mümkün değil; doğrudan yt-dlp kullanılıyor…",
    "{0} connections": "{0} bağlantı",
    "→ Continuing from {0}": "→ {0} noktasından devam ediliyor",
    # Speed limit / scheduler / when done
    "Speed & Schedule": "Hız ve Zamanlayıcı",
    "Speed limit": "Hız sınırı",
    "Speed Limit": "Hız Sınırı",
    "Unlimited": "Sınırsız",
    "Custom…": "Özel…",
    "All downloads together:": "Tüm indirmeler toplam:",
    "0 = unlimited. Applies to running downloads at once (videos downloaded directly by yt-dlp get it when they start). Also in the notification area menu.":
        "0 = sınırsız. Süren indirmelere hemen uygulanır (doğrudan yt-dlp ile inen videolara başlarken uygulanır). Bildirim alanı menüsünde de var.",
    "Limit: {0}": "Sınır: {0}",
    "Scheduler": "Zamanlayıcı",
    "Scheduler (every day)": "Zamanlayıcı (her gün)",
    "Start paused and queued downloads at": "Duraklatılmış ve sıradaki indirmeleri başlat:",
    "Pause all downloads at": "Tüm indirmeleri duraklat:",
    "The app must be running (e.g. “Start with Windows”). Add downloads with “Don't start now” or pause them to leave them for the scheduler. While downloads run, Windows does not go to sleep.":
        "Uygulamanın açık olması gerekir (ör. “Windows ile başlat”). Zamanlayıcıya bırakmak için indirmeleri “Şimdi başlatma” ile ekleyin veya duraklatın. İndirme sürerken Windows uyku moduna geçmez.",
    "When downloads finish": "İndirmeler bitince",
    "When Downloads Finish": "İndirmeler Bitince",
    "Then:": "Sonra:",
    "Do nothing": "Hiçbir şey yapma",
    "Quit the app": "Uygulamadan çık",
    "Sleep": "Uyku moduna geç",
    "Shut down the computer": "Bilgisayarı kapat",
    "Runs once, after the last download completes, with a countdown you can cancel; then it switches back to “Do nothing”.":
        "Son indirme bitince bir kez, iptal edilebilir bir geri sayımla çalışır; sonra “Hiçbir şey yapma”ya döner.",
    "When done: {0}": "Bitince: {0}",
    "All downloads are finished. The app quits in {0} s.": "Tüm indirmeler bitti. Uygulama {0} sn sonra kapanacak.",
    "All downloads are finished. The computer goes to sleep in {0} s.": "Tüm indirmeler bitti. Bilgisayar {0} sn sonra uyku moduna geçecek.",
    "All downloads are finished. The computer shuts down in {0} s.": "Tüm indirmeler bitti. Bilgisayar {0} sn sonra kapanacak.",
    "Now": "Şimdi",
    # Site grabber
    "Site Grabber": "Site Yakalayıcı",
    "Site Grabber…": "Site Yakalayıcı…",
    "Web page address, e.g. https://example.com/files/": "Web sayfası adresi, ör. https://example.com/dosyalar/",
    "Scan Page": "Sayfayı Tara",
    "Scanning page…": "Sayfa taranıyor…",
    "The page could not be read: {0}": "Sayfa okunamadı: {0}",
    "{0} links found on {1}": "{1} sayfasında {0} bağlantı bulundu",
    "Show:": "Göster:",
    "Other links": "Diğer bağlantılar",
    "Filter by name or address (e.g. .zip, 1080p)": "Ada veya adrese göre süz (ör. .zip, 1080p)",
    "Select All": "Tümünü Seç",
    "Select None": "Hiçbirini Seçme",
    "Type": "Tür",
    "Category": "Kategori",
    "Address": "Adres",
    "Don't start now (start with Resume or the scheduler)": "Şimdi başlatma (Sürdür ile veya zamanlayıcıyla başlar)",
    "Download {0} files": "{0} dosyayı indir",
    "Add {0} downloads?": "{0} indirme eklensin mi?",
    "{0} hidden by the filters above": "{0} tanesi yukarıdaki filtrelerde gizli",
    "Open in Browser": "Tarayıcıda Aç",
    "Lists the file links of a web page (archives, documents, music, video…) so you can download the ones you pick in one go. For pages behind a login or a bot check, open the page in the browser, right-click it and choose “Download all files on this page…”.":
        "Bir web sayfasındaki dosya bağlantılarını (arşiv, belge, müzik, video…) listeler; seçtiklerinizi tek seferde "
        "indirirsiniz. Giriş isteyen veya bot korumalı sayfalarda sayfayı tarayıcıda açın, sağ tıklayıp "
        "“Bu sayfadaki tüm dosyaları indir…” seçin.",
    "The site did not let the app read this page ({0}{1}). Open it in the browser, right-click the page and choose “Download all files on this page…”: the extension scans it as you see it.":
        "Site, uygulamanın bu sayfayı okumasına izin vermedi ({0}{1}). Sayfayı tarayıcıda açın, sağ tıklayıp "
        "“Bu sayfadaki tüm dosyaları indir…” seçin: eklenti sayfayı sizin gördüğünüz haliyle tarar.",
    "Remove {0} download(s) from the list?": "{0} indirme listeden silinsin mi?",
    "Also move the downloaded files to the Recycle Bin ({0})": "İndirilen dosyaları da Geri Dönüşüm Kutusu'na taşı ({0})",
    "These files could not be deleted and stay in the list:": "Şu dosyalar silinemedi ve listede kaldı:",
    "the file is open in another program": "dosya başka bir programda açık",
    "could not be moved to the Recycle Bin (error {0})": "Geri Dönüşüm Kutusu'na taşınamadı (hata {0})",
    "Also move the downloaded files to the Trash ({0})": "İndirilen dosyaları da Çöp Kutusu'na taşı ({0})",
    "Remove {0} download(s) and move the files to the Trash?": "{0} indirme kaldırılıp dosyaları Çöp Kutusu'na taşınsın mı?",
    "could not be moved to the Trash": "Çöp Kutusu'na taşınamadı",
    "Use encrypted DNS (for networks that restrict sites such as YouTube)": "Şifreli DNS kullan (YouTube gibi siteleri kısıtlayan ağlar için)",
    "Site addresses are looked up at Cloudflare (1.1.1.1) instead of the network's DNS. Applies to downloads started from now on; system settings do not change.":
        "Site adresleri ağın DNS'i yerine Cloudflare'e (1.1.1.1) sorulur. Bundan sonra başlayan indirmelerde geçerlidir; sistem ayarları değişmez.",
    "Start when I log in (in the notification area)": "Oturum açılınca başlat (bildirim alanında)",
    "When starting at login, stay hidden in the notification area": "Oturum açılınca pencereyi açma, bildirim alanında beklesin",
    "The app must be running (e.g. “Start when I log in”). Add downloads with “Don't start now” or pause them to leave them for the scheduler. While downloads run, the computer does not go to sleep.":
        "Uygulamanın açık olması gerekir (ör. “Oturum açılınca başlat”). Zamanlayıcıya bırakmak için indirmeleri “Şimdi başlatma” ile ekleyin veya duraklatın. İndirme sürerken bilgisayar uyku moduna geçmez.",
}
