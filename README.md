# Linux Download Manager

Ubuntu masaüstü için çok bağlantılı indirme yöneticisi (**Python 3.12 + PySide6**). Tarayıcı eklentisiyle indirmeleri yakalar, video indirir, biten dosyaları rclone ile Google Drive'a gönderir. Windows sürümü: [windows-indirme-yoneticisi](https://github.com/ssahisn7/windows-indirme-yoneticisi).

## Özellikler

**İndirme**
- 1–16 bağlantılı parçalı indirme (HTTP Range); `429/503`'te bağlantı sayısı düşer ve `Retry-After`'a uyulur, Range yoksa tek akış. İndirme sonunda bütünlük kontrolü.
- Duraklat/sürdür; parça durumu `downloads.json`'da tutulur, uygulama yeniden açılınca kaldığı yerden devam eder.
- Liste dosyası bozulursa son sağlam açılıştaki yedekten (`downloads.bak`) geri yüklenir; bozuk dosya `downloads.bozuk-*.json` olarak saklanır ve o durdukça yarım dosyalar silinmez.
- Hız sınırı (süren indirmelere anında uygulanır), zamanlayıcı (her gün başlat/duraklat; bitince çık, uyku, kapat), pano izleme, kategoriler, arama, silerken Çöp Kutusu'na taşıma.
- Video: yt-dlp + ffmpeg (+ YouTube için deno). Ayarlar ▸ Video'dan resmi GitHub sürümleri SHA-256 doğrulamasıyla kurulur (x86_64, arm64). Video ve ses aynı anda çok bağlantıyla iner. İptal/silmede yt-dlp geçici dosyaları (`.part`, `.ytdl`) silinir. Ayrıntı penceresinde sade Türkçe günlük, *Teknik ayrıntıları göster* ile ham hali.
- **Şifreli DNS (Ayarlar ▸ Genel, varsayılan kapalı):** ağın DNS'i YouTube gibi siteleri kısıtlıyorsa uygulama ve yt-dlp adresleri Cloudflare'den (1.1.1.1, HTTPS) sorar; ulaşılamazsa sistem DNS'i kullanılır. Sistem ayarları değişmez. Migurdex'in kendi süreci kapsam dışıdır.

**Tarayıcı eklentisi** (Chrome, Chromium, Edge, Brave, Opera, Firefox)
- İndirmeleri yakalar; uygulama kapalıysa onu başlatır (native messaging). Uygulama indirmeyi alamazsa (tek kullanımlık bağlantı, IP başına tek bağlantı) indirme tarayıcıda kesintisiz sürer.
- Yan panel `Alt+Shift+D`, sayfa videosu `Alt+Shift+V`; medya kartlarında video önizlemesi, oynatıcıda seçili ses/altyazı dili, son 200 indirme.
- Site kuralları: alan adına göre dosya adı şablonu (`{title}`, `{name}`, `{host}`), alt klasör, tercih edilen ses/altyazı dili.
- Sağ tık ▸ *Bu sayfadaki tüm dosyaları indir…*: sayfadaki dosya bağlantılarını (arşiv, belge, müzik, video…) türe göre süzüp toplu indirme (**Site Yakalayıcı**). Uygulamanın araç çubuğundan adres yazarak da taranabilir; ama giriş isteyen, JavaScript ile çizilen ya da bot korumalı (Cloudflare) sayfaları yalnız tarayıcıdaki sağ tık taraması görür. Filtrede gizlenen bağlantı sayısı pencerede yazar.
- *Farklı indir*'de ikinci motor olarak tarayıcı içi FFmpeg/WASM: 256 MB'a kadar doğrudan medya ve tamamlanmış HLS (canlı, şifreli, ayrı ses akışlı HLS için masaüstü motoru).
- Eklenti uygulamanın dilini kullanır ve uygulamanın yeni sürümünü görünce kendini yeniden yükler.

Türkçe/İngilizce arayüz. Telemetri yok; yerel köprü (`127.0.0.1:48213`) yalnız eklentiden gelen istekleri kabul eder.

## Kurulum (Ubuntu 24.04)

Masaüstü uygulamasıdır: grafik ekranı olmayan sunucuda çalışmaz; XRDP/VNC ile açılmış bir masaüstü oturumu (`DISPLAY` veya `WAYLAND_DISPLAY`) gerekir.

```sh
sudo apt install python3-venv libxcb-cursor0 libegl1 libgl1 libxkbcommon0 libdbus-1-3
sh linux/setup.sh     # sanal ortam, paketler, menü girdisi, masaüstü kısayolu
linux/run.sh          # başlat (sonra menüden de açılır)
```

`setup.sh` `sudo` kullanmaz, sistem paketi kurmaz; eksikleri ekrana yazar. GNOME'da tepsi simgesi için *AppIndicator and KStatusNotifierItem Support* eklentisini açın; simge yoksa uygulama pencereyle açılır.

| Ne | Nerede |
|---|---|
| Sanal ortam, ayarlar, indirme listesi, araçlar | `~/.local/share/linux-download-manager/` |
| Menü girdisi / masaüstü kısayolu | `~/.local/share/applications/linux-download-manager.desktop`, masaüstü klasörünüz |
| Oturum açılınca başlatma (Ayarlar ▸ Genel) | `~/.config/autostart/linux-download-manager.desktop` |
| İndirmeler | `~/Downloads/Linux Download Manager` |
| Eklenti klasörleri | `~/Downloads/Linux Download Manager/Browser Plugins/<Tarayıcı>` |

Kaldırma (indirilen dosyalar kalır; önce uygulamayı kapatın):

```sh
rm -rf ~/.local/share/linux-download-manager ~/.local/share/applications/linux-download-manager.desktop ~/.config/autostart/linux-download-manager.desktop "$(xdg-user-dir DESKTOP)/linux-download-manager.desktop"
```

**Eklentiyi yükleme:** Ayarlar ▸ Tarayıcı ▸ *Dosyaları hazırla* → *Eklenti sayfasını aç* (açılmazsa *Adresi kopyala*) → *Geliştirici modu* → *Paketlenmemiş öğe yükle* → ilgili klasör. Firefox: *Kalıcı eklentiyi kur* düğmesi Mozilla imzalı eklentiyi son Release'ten açar; Firefox yalnız indirirse `about:addons` ▸ dişli ▸ *Dosyadan eklenti kur…*. Yeni sürümleri Firefox kendisi alır. Native host kaydı (`local.linuxdownloadmanager`) tarayıcının yapılandırma klasörüne yazılır; tarayıcı hiç açılmamışsa yazılmaz.

Güncelleme için GitHub hesabı ya da token gerekmez.

## Tamamlanan videoları klasöre taşıma

Ayarlar ▸ Genel ▸ *Tamamlanan videoları şuraya taşı* (boşsa kapalı). Biten videolar bu klasöre taşınır.

- Aynı ad varsa `(2)` eklenir. Hedef bağlı değilse hiçbir şey taşınmaz ve bildirim çıkar.
- Başarısız taşıma, bağlam menüsündeki *Hedef klasöre taşı* ile yeniden denenir.
- Eski geçmiş taşınmaz.
- Hedef klasör sabit bağlantıyı desteklemeli (ext4, btrfs, NTFS; FAT/exFAT olmaz).

## Disk koruması ve Drive gönderimi (sunucu)

**Disk koruması:** Yeni indirme, bittiğinde en az **20 GB** boş kalacaksa başlar. Durunca boş alan **40 GB**'ı geçene kadar bekler, 5 dakikada bir bakar. Boş alan **5 GB**'ın altına inerse süren indirmeler yarım dosyalarıyla sıraya döner.
- Eşikler `settings.json`'dadır: `diskStopGB`, `diskResumeGB`, `diskCriticalGB`, `diskCheckSeconds`. Uygulama kapalıyken değiştirin.
- Kayıtlar: `journalctl -t linux-download-manager -f`.

**Drive gönderici** (`linux/drive_outbox.py`, kurulum `linux/install-drive-outbox.sh`, systemd zamanlayıcısı dakikada bir):
- `Drive-Gonder` klasöründeki hazır dosyalar tek `rclone copy --transfers 8` ile, klasör yapısı korunarak Google Drive'a (varsayılan `gdrive:Sunucu-Aktarim`, kurulumda `DRIVE_REMOTE` ile değişir) yüklenir. Her dosya Drive'da doğrulanıp kayıt defterine yazılır, yerel kopya çöpe taşınır.
- Dosyaları gönderilip boşalan klasörler 10 dakika dokunulmadan kalınca silinir; `Drive-Gonder`'in kendisi ve içinde dosya olan (inmekte olan dahil) klasörler kalır.
- Kayıtta yüklü görünüp Drive'da olmayan dosya yeniden gönderilir.
- Google hız sınırında paralellik yarıya iner.
- Günlük yükleme sınırında (~750 GB, her hesapta aynı) 4 saat beklenir; bu sırada disk dolarsa indirmeler disk korumasıyla bekler.
- Yetki hatasında `rclone config reconnect gdrive:` gerekir.
- Ayarlar systemd drop-in'inde: `UPLOAD_PARALEL` (1–16, varsayılan 8), `UPLOAD_LIMIT_BEKLEME_SAAT` (4).

## Uygulama içi güncelleme

Yeni Release çıkınca ana pencerede yeşil **Güncelleme var** düğmesi görünür; açılışta ve 6 saatte bir bakılır. Seçenekler: *Şimdi kur*, *İndirmeler bitince kur*, *Sonra*.

- Kaynak zip'i `app/ linux/ Extension/ tests/` klasörlerini değiştirir; eskisi `<klasör>-yedek-<sürüm>` olarak kalır.
- `requirements.txt` değiştiyse paketler önce kurulur; kurulamazsa güncelleme yapılmaz.
- Uygulama yeniden açılır, indirmeler kaldığı yerden sürer.

Firefox eklentisi ayrıca `firefox/updates.json` üzerinden Firefox tarafından güncellenir. İmzalama: `python3 firefox/imzala.py`; çıkan `dist/linux-download-manager-firefox.xpi` her Release'e eklenir.

## Sınırlar

- Ubuntu'nun snap Firefox/Chromium'u native host'u çalıştıramayabilir: yakalama çalışır ama uygulamayı elle açın.
- Wayland'da pencereyi tarayıcıdan öne getirmek pencere yöneticisine bağlıdır.
- Kapatma/uyku `systemctl` ile yapılır; oturum yetki isteyebilir.

## Proje yapısı

```
Extension/    tarayıcı eklentisi
app/mcdm/     segmented (motor) · store (kuyruk) · fastvideo · video · grabber (Site Yakalayıcı) · scheduler
              handoff (taşıma) · diskguard · updater · server (köprü) · nativehost · ui/
app/tests/    Python testleri        tests/   eklenti testleri (node)
firefox/      imzala.py · updates.json (Firefox eklentisinin imzası ve güncellemesi)
linux/        setup.sh · run.sh · drive_outbox.py · drive_cleanup.py · install-drive-outbox.sh
```

Sürüm notları [Releases](../../releases) sayfasında. Uygulama ve eklenti aynı sürüm numarasını taşır.

## Lisans

MIT, telif ssahisn7 — [LICENSE](LICENSE). Eklentideki `@ffmpeg/core` GPL-2.0-or-later (`Extension/vendor/`). Diğer bileşenler: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

## Anime özellikleri (isteğe bağlı)

Varsayılan olarak kapalıdır; indirme yöneticisi bunlar olmadan da eksiksiz çalışır. Uygulama hiçbir içerik barındırmaz; adı geçen sitelerle bağlantısı yoktur. İndirdiğiniz içeriğin telif haklarına ve sitelerin kullanım koşullarına uymak size aittir.

### Anime sezonları

**Aç/kapa:** Ayarlar ▸ Genel ▸ *Anime özellikleri*. Yeni kurulumda kapalıdır; açılınca Anime Siteleri sekmesi, *Sezonlar / Softsub* ve *Anime listesi* düğmeleri ve eklentinin anime sitelerindeki *Sezon indir* panelleri görünür. Kapalıyken uygulama anime isteklerini (sezon kuyruğu, Anizium araması, AnimeciX/TürkAnime) reddeder, eklenti de sezon kuyruğunu yoklamaz. 1.7.29'dan önce kurulmuş uygulamalarda açık kalır.

**Başlatma**
- **Anizium:** bölüm sayfasındaki *Sezon indir + softsub* düğmesi; sezonları, kayıt kökünü, kaliteyi ve altyazı dilini seçin. Eklenti kendi sekmesinde bölümleri açıp video ve altyazıyı yakalar; tarayıcı açık olmalı.
- **AnimeciX:** sezon sayfasındaki düğme; kaynak sırası sitenin seçimi → Tau Video → OK.ru, hiçbiri yoksa bölüm denenenler yazılarak atlanır.
- **TürkAnime arşivi:** Ayarlar ▸ Anime Siteleri'nden bu bilgisayara kurulur; arşivdeki *Sezon indir* ile başlar. Sezon boyunca aynı fansub'da kalınır.
- TürkAnime'deki video kalite eşiğinin (varsayılan 1080p) altındaysa önce Anizium (4K yoksa 1080p), sonra AnimeciX denenir; daha iyisi yoksa TürkAnime'deki iner.
- **Migurdex (son durak):** AnimeciX / TürkAnime'de bölüm 1080p'nin altındaysa ya da hiç yoksa [Migurdex](https://github.com/roxyrekt/Migurdex)'in siteleri denenir (Anizium ve AnimeciX hariç). Hiçbir yerde 1080p yoksa en yüksek kalite iner, eşitse AnimeciX/TürkAnime'deki. Kaynaklar indirilmeden önce sınanır: listelenip inmeyen (HTTP 400/403, video yerine sayfa) kaynaklar elenir. Migurdex Ayarlar ▸ Anime Siteleri ▸ *Migurdex* ▸ *Kur* ile kurulur/güncellenir (resmi GitHub sürümü, `sha256sums.txt` ile doğrulanır, `~/.local/share/migurdex`); uygulama API'sini gerekince yalnız 127.0.0.1:7045'te başlatır. Ayarlar ▸ Anime Siteleri'nden kapatılabilir. Cloudflare'li siteler (TrAnimeIzle, Anizm, OpenAnime) sunucu IP'sinden 403 verebilir.

**Anizium kaynak sırası:** seçilen kalitede MP4 (ör. 4K) → 2K MP4 → 1080p MP4 → HLS → *Beta*.
- Sonraki kaynağa yalnız gerçek aktarım hatasında geçilir (HTTP 4xx/5xx, kopma, zaman aşımı, atlanan HLS parçası); disk dolu gibi hatalar kaynağı değiştirmez.
- Düşüş yalnız o bölüm içindir; sonraki bölüm yine ilk kaliteden başlar. HLS ve Beta en fazla 1080p'dir.
- Kalitesi doğrulanamayan bağlantı seçilmez; yedek kaynağın çıktısı ffprobe ile (MP4, süre, çözünürlük, ses) doğrulanır.

**Bir bölüm sezonu durdurmaz**
- Kaynakların hepsi hata verirse ya da 5 dakikada yakalama gelmezse bölüm atlanır, sezon sürer.
- Atlananlar en sonda bir kez daha, yarım dosyadan devam ederek denenir; yine olmazsa "Hata" olur.
- Art arda 3 bölüm atlanırsa (site, oturum veya tarayıcı sorunu) sezon duraklar ve sebebini yazar.
- Disk yüzünden duran sezon, yer açılınca kendiliğinden sürer.

**Dosyalar:** `<kök>/<Dizi>/Sezon N/` altında `Dizi - S01E01 [2160p.original].mp4` ve aynı adlı `.srt`. Var olan dosyanın üzerine yazılmaz. Sezon 0 (özel bölümler) ve 0. bölümler desteklenir.

**Softsub (isteğe bağlı, varsayılan kapalı):** Video ve SRT bitince FFmpeg görüntü/sesi yeniden kodlamadan altyazılı MKV yapar. Kaynaklar `Kaynak/`, çıktılar `Softsub/` altında kalır. Yaklaşık bir video boyutu ek alan ister. Yarım `.pending-*.mkv` dosyaları korunur. Bitmiş sezonlara sonradan *Seçilenlere softsub yap* ile uygulanabilir; bunun için tarayıcı gerekmez.

**Sezonlar penceresi**
- *Duraklat*, *Sürdür / yeniden dene*, *Öne al / şimdi başlat*, *Sezonu iptal et*. İptal yarım parçaları siler, biten video/SRT/MKV kalır.
- Hatalı bölümde sağ tık ▸ *AnimeciX'te dene* / *TürkAnime arşivinde dene*.
- *Konumu güncelle…*: taşınmış kaynak dosyaları yeniden bulur.
- Sezon bitince toplam boyut bildirimde ve listede görünür.
- 50+ bölümlü sezonda varsayılan tek bağlantıdır. Bir sezon en fazla 999 bölüm olabilir.

**Eklenti güncellenince** tarayıcıda eklentiyi yeniden yükleyip açık dizi sayfasını yenileyin.

### Anime listesi

Araç çubuğu ▸ *Anime listesi*. Markdown tablodaki animeler Anizium'da sırayla aranır, her birinin bütün sezonları kuyruğa girer, bitince sıradakine geçilir.

- **Dosya:** `| # | Anime Adı | TV | OVA | Film | Notlar |` satırları; *Listeyi içe aktar…* ile eklenir, aynı ad iki kez eklenmez. Ad içindeki parantez (`Enen no Shouboutai (Fire Force)`) ikinci arama adı olur.
- **Eşleşme:** İngilizce ad ve TMDB numarası AnimeciX'ten alınır (Anizium İngilizce ad kullanır). Tam eşleşme yoksa satır *Seçim bekliyor* olur, liste sıradakiyle sürer; *Seç…* ile seçin ya da *Arama adı…* ile başka ad deneyin (verilen adın yanında listedeki ad da aranır).
- **AnimeciX'te ara / TürkAnime'de ara:** Anizium'da olmayan anime bu sitelerde aranır; bulunan sezonlar AnimeciX kuyruğuna girer (`<Dizi>/Sezon N`, sitenin en iyi kalitesi) ve Sezonlar penceresinde görünür. TürkAnime'de dizinin sayfası, numaralı sezonları (`-2nd-season`, `-season-2`, `-2`, `-r`, `-s`) ve OVA/özel sayfaları kendiliğinden iner; part'lar, yan seriler ve filmler *Seç…* ile eklenir. Atlanan bölüm sayısı bitince *Not* sütununa yazılır.
- **Anizium'da yoksa kendiliğinden** AnimeciX, TürkAnime, Migurdex sırayla aranır; ilk tam eşleşmede başlar, hiçbirinde yoksa bulunan yakın seriler *Seç…*'e gelir. *Migurdex'te ara* düğmesi yalnız Migurdex'te aratır.
- **TürkAnime'de çalışan kaynak yoksa** (yalnız Sibnet/Uqload) bölüm atlanmaz, AnimeciX'te aranır (anime listesinden geldiyse onun adlarıyla da); orada da yoksa iki sitenin nedeni yazılarak atlanır. Arşivde numarasız bölümler (OVA, özel) son numaralı bölümden sonra sırayla numaralanır.
- **Sıra listesi:** Animenin Anizium sayfasındaki "Sıra" okunur. Filmler ve "Ana Hikayeden Bağımsız" OVA'lar Sıra düzeniyle bütün listenin **en sonunda** iner. Ana hikâyeye bağlı ayrı seriler (Shippuden, Boruto) kendiliğinden inmez, *Seç…* ile eklenir. Başlamış ya da bitmiş satırda *Sırayı oku* eksik parçaları ekler, inenlere dokunmaz.
- **Seçimi geri al…:** Yanlışlıkla seçilen serinin sezonları kuyruktan çıkar, seri *Seç…* listesine döner (en sonda kendiliğinden inmez). İnmeye başlamış seri geri alınmaz; Sezonlar penceresinden iptal edilir.
- **Düğmeler:** *Yeniden dene*, *Atla*, *Az bölümlü önce* (bekleyenleri bölüm sayısına göre dizer), *Yukarı/Aşağı*, *Sil* (dosyalara dokunmaz).
- **Başlat/Duraklat:** *Duraklat* listenin kuyruktaki sezonlarını da durdurur; *Başlat* yalnız kendi durdurduklarını sürdürür. Liste duraklatılmışsa durum satırında "LİSTE DURAKLATILDI" yazar.
- Liste sezonları softsub yapmaz (MP4 + SRT). Tarayıcı yanıt vermezse arama 10 dakika sonra yeniden denenir.

### Diğer

- *Tümünü Duraklat / Sürdür* AnimeciX ve TürkAnime kuyruğunu da kapsar.
- *Tamamlanan videoları şuraya taşı* açıksa bölümler (video + SRT birlikte) `<klasör>/<Dizi>/Sezon N/` altına taşınır; softsub yapılan sezonlar taşınmaz.
- Gerçek Beta oynatıcısı denenmedi.
- Belirsiz dilli altyazıda rastgele parça seçilmez.
- Modüller (`app/mcdm/`): seasons · animelist · anizium_lookup · animecix · turkanime · migurdex · tka_local
