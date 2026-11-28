# DDR Intelligence etibarlılıq auditi

28 noyabr 2026 · yerli branch `audit/ddr-reliability` · baza `e051f25af2d332d6b54081e8c3c8cd160f95ce23`

DDR Intelligence gündəlik qazma hesabatlarını strukturlaşdırır, təzyiq şəklindəki nöqtələri çıxarır, nəticələri SQL-də saxlayır və hesabat, fəaliyyət, trend, anomaliya namizədi və mənbəli chat görünüşləri təqdim edir. Açıq nümunə bazası hesabatların çıxarılmış mətnini saxlayır. Keçmiş PDF-lərin orijinal baytları bu snapshot-a daxil edilməyib.

## Başlanğıc və məlumat inventarı

İş qovluğunda repozitoriya yox idi. GitHub `main` təmiz klonlandı, ölçmə üçün baza commit-i ayrıca worktree-də açıldı. Tarixçədə `main` və əvvəlki son uyğunluq branch-i görünürdü. Tətbiqin konfiqurasiyası, Streamlit entrypoint-i, Alembic 0001–0006, Docker/Compose, GitHub Actions, parser, plot, analitika, chat, UI, test və audit skriptləri inventarlaşdırıldı. Tətbiq edilən `AGENTS.md` tapılmadı.

| Göstərici | Yoxlanmış nəticə |
|---|---|
| Fiziki mənbələr | Orijinal DDR PDF və giriş ZIP arxivləri 0. 60 orijinal plot PNG-si tarixi manifestdəki SHA-256 ilə eynidir. 62 overlay PNG-si 60 fərqli hash-ə malikdir. 1 fəaliyyət modeli, onun metadatası və 1 OCR manifesti mövcuddur. |
| SQLite | 1 060 unikal mənbə hash-i, 1 000 hesabat, 1 765 səhifə, 10 983 əməliyyat, 5 065 bölmə, 52 204 cədvəl sətri, 30 946 çıxarılmış dəyər, 244 avadanlıq nasazlığı, 18 895 retrieval fraqmenti, 60 plot və 1 009 nöqtə. Saxlanmış orijinal bayt sətri 0. `integrity_check` və `quick_check` OK, FK pozuntusu 0, sxem 0006. |
| Tarix və quyu | Dövr sonu 1980-01-01–2018-01-25. 985 fərqli tarix və 14 DDR quyu identifikatoru. Quyu/tarix boşluğu və eyni quyu üzrə eyni tarixdə təkrar qrup 0. Eyni tarix bir neçə quyu üzrə ola bilər. 1980-ci il başlanğıc tarixi şübhəli tarix yoxlamasına düşür. Tarixi əhatə yüklənmiş metadata və PDF-dən çıxarılmış dövrə əsaslanır. |
| 45/46 fərqi | Xam müqayisədə 46 period-end spud-dan əvvəl gəlir. `15_9_19_S_1992_09_17.pdf` düz 1 gün fərqlə toleransa düşür. Standart trend siyasətində fərqi 1 gündən çox olan 45 qeyd istisna edilir. |
| Sentinel | Saxlanmış səhifə mətnində 4 025 `-999.99` var. `-999.9` də normalizasiya qaydasında dəstəklənir. SQLite-ın normallaşdırılmış rəqəm sütununda bu iki ədədin sayı 0-dır. |
| Mənbə uyğunluğu | Plot ailələri və təkrar `Well_01` seriyaları ayrı saxlanır. 120 xəritələmə qeydinin hamısı açıqdır. Pressure-time Y vahidi və SoR açıqlaması üçün təsdiqli mənbə tapılmadı. |
| Anomaliya | 1 482 namizəd, 0 insan rəyi. 191 IsolationForest namizədi 10 916 uyğun əməliyyatdan gəlib və 17-si rule namizədləri ilə üst-üstə düşür. |

Orijinal `Task Description.docx`, `PDF_version_1000.zip`, `pressure_plots.zip` və `pressure_time_plots.zip` adları bootstrap skripti və tarixi sənədlərdə qeyd olunur. Repo tarixçəsində, yoxlanmış lokal giriş qovluqlarında və bağlı Google Drive-da dəqiq adlarla tapılmadı. Korpusun, törəmə hesabat mətnlərinin və şəkillərin ictimai paylaşım hüququ ayrıca təsdiq tələb edir.

## Prioritet tapıntılar

| Prioritet və yer | Müşahidə və təsir | İcra olunan dəyişiklik |
|---|---|---|
| P0 · `streamlit_app.py:main`, `ui/pages.py:uploads/mappings/trends` | Açıq demo yükləmə və ortaq ekspert rəyi formalarını göstərirdi. Saxta rəy və müvəqqəti məlumat itkisi riski. | Açıq build kodu yalnız paketlənmiş seed-in təzə surətini oxuyur. Özəl rejim OIDC-nin təsdiqli, müddəti bitməmiş e-poçt iddiasını və allowlist-i yoxlayır. Rəylərdə bu kimlik saxlanır. |
| P0 · `services/processor.py:process_file` və `services/uploads.py:process_uploads` | Eyni adlı fayllar eyni müvəqqəti yolu yazırdı. Extraction savepoint-i indeks və fayl yazılışından tez bağlanırdı. Xarici temp qovluğundakı plot portativ yol yoxlamasından keçmirdi. | Hər fayl ayrı yola yazılır. Struktur, indeks və fayl baytları bir savepoint-də saxlanır. DB hash-i dublikatı qoruyur. Yeni plot görsəli saxlanmış bayt və marker mənbəyindən göstərilir. |
| P0 · `plots/pressure_profile.py:digitize_pressure_profile`, `chat/handlers.py:_plot_trend` | Formatı təsdiqlənməmiş şəklə PSI və ft daşınırdı. Təzyiq-zaman trendi eyniadlı seriyanı müxtəlif fayllardan birləşdirə bilirdi. | Paketlənmiş mənbənin adı və hash-i tutuşdurulur. Digər formatda yalnız piksel namizədləri qalır. Trend üçün bir konkret plot və seriya tələb olunur. |
| P0 · `requirements.txt`, `pyproject.toml` | Lokal ilkin dependency audit 3 paketdə 56 bildiriş qaytardı. Yükləmədə istifadə edilən Pillow əsas risk sahəsi idi. | Pillow 13, pytest ≥9.0.3 və pip ≥26.2 istifadə edildi. Son lokal skan 0 məlum bildiriş qaytardı. |
| P1 · `chat/handlers.py:_report_lookup/_daily_summary/_equipment_failures` | Bəzi tarixli suallar trend və ya ümumi axtarış xaricində tələb olunan tarixi udurdu. Bəzi xülasə istinadları səhifə 1-i fərz edirdi. | Sorğu filtrləri SQL-ə bağlanır. Mənbə səhifəsi saxlanmış bölmədən götürülür. Chat istinadı hesabat və çıxarılmış səhifə görünüşünə keçir. |
| P1 · `ui/pages.py:chat`, `chat/service.py:answer_question` | Açıq provider konfiqurasiyası konteksti sorğu üzrə razılıq olmadan ötürə bilərdi. Modelin mətni deterministik cavabı əvəz edirdi. | Xarici ötürmə hər sorğu üçün seçimdir. Sənəd fraqmentləri və ya seçilmiş bir şəkil işlənə bilər. Model mətni ayrıca görünür, cavab faktları yerli qalır. |
| P1 · `pdf/ocr.py:parse_scanned_pdf`, `pdf/document.py:parse_document_pdf` | OCR piksel limiti raster yaradıldıqdan sonra işləyirdi. Hybrid OCR başlığı seçilmiş ikinci səhifədən götürə bilirdi. | Rasterdən əvvəl piksel yoxlaması, Tesseract vaxt limiti, faktiki səhifə 1 və birləşdirilmiş zaman/sentinel mənşəyi yoxlanır. |
| P1 · `tests/integration/test_postgres_persistence.py` | Yenidən qoşulma testi dəyərləri DB-də saxlayırdı, amma indeks sətri sayına yeni yükləmənin fraqmentləri daxil edilmirdi. | Dəqiq say hər iki sənədin fraqmentlərini əhatə edir. Eyni hash-i iki paralel PostgreSQL yükləməsi ilə sınaqdan keçirir. |
| P2 · `ui/pages.py:activities/reports/trends/plots` | Fəaliyyət cəmi ilk 5 000 sətirdən hesablanırdı. Qrafik UI-si iki plot növünü eyni keçiddə yükləyirdi, namizəd balı faiz formasında görünürdü. | SQL tam filtr nəticəsini aqreqasiya edir və detalları səhifələyir. Trend qrafiki uyğun vahid və quyuya bağlanır. Aktiv plot növü tələb üzrə açılır. Piksel və rəqəmlər ekran üçün yuvarlaqlaşdırılır. |
| P3 · `ui/pages.py:overview` və `ui/components.py` | Korpus metrikləri fiziki fayl mövcudluğunu göstərmirdi. İstinadlar əsasən xam JSON idi. | Demo rejimi, orijinal PDF sayı və trend istisnaları görünür. Lokal mənbə düymələri əlavə edilib. |

## Tətbiq ssenariləri

| Ssenari | Canlı baza build-i | Yerli branch və sübut |
|---|---|---|
| A · Bir və ya bir neçə PDF yükləmə | Forma görünür. Məlumat yazan yoxlama aparılmadı. | Özəl workspace forması OIDC-claim simulyasiyası ilə açıldı. Sintetik native fayllar service və PostgreSQL testindən keçdi. |
| B · Tanınma və emal statusu | UI 50 MB göstərir və etibarlı backend limiti fərqlənir. | Şəkil formatı, PDF imzası, ölçü, ZIP həddi və təkrar aşkarlanır. ZIP üzv statusları və qismən tamamlanma test olunub. |
| C · Hesabat, əməliyyat, mətn, cədvəl | İşlənmiş hesabat və bölmələr brauzerdə görünür. | Mənbə və canon label görünüşləri, tarix filtrləri, OCR səhifə işarəsi və SQLite/PostgreSQL yoxlamaları. Real skanlar üzrə struktur dəqiqliyi açıqdır. |
| D · Orijinal mənbə və səhifə | Nümunə hesabatda çıxarılmış mətn və sənəd hash-i görünür. | Chat-dan mənbə səhifəsinə brauzer keçidi yoxlandı. Saxlanmış PDF üçün hash-verified yükləmə, seed üçün orijinalın olmadığı statusu. |
| E · Quyu, tarix və fəaliyyət axtarışı | Quyu və hesabat seçimi var. | SQL-də tarix, quyu, mətn və fəaliyyət filtrləri. Chat yoxlamasına mövcud olmayan, etibarsız və tərs sıra ilə daxil edilən tarixlər daxildir. |
| F · Orijinal plot və overlay | Hər iki ailə, mənbə və overlay görünür. Təzyiq-zaman vahidi naməlum. | Paketlənmiş nümunələrdə marker, kalibrasiya, legend və overlay testləri. Yeni formatda piksel-only rejim. Ekspert ölçü dəqiqliyi açıqdır. |
| G · Mənbəli chat | Korpusdan kənar neft qiyməti sorğusu cavablandırılmadı. Açıq paneldə OpenAI konfiqurasiyası və bağlı VLM görünür. | EN/AZ deterministik cavablar, lokal istinad keçidi, provider fallback və vizual stub testləri. |
| H · Namizəd və review | Namizəd filtrləri görünür. Canlı rəy yazılmayıb. | Erişim və append-only rəylər yoxlanıb. Ekspert annotasiyası tələb olunur. |
| I · Restart davamlılığı | Müvəqqəti SQLite, canlı restart sınağı aparılmadı. | Yerli PostgreSQL server restartından sonra eyni PDF baytları, SHA-256, hesabat, səhifə mətni və retrieval qeydləri qalıb. |
| J · Xəta | Limit ziddiyyəti var. | Zədələnmiş/arxiv, boş, şifrəli PDF və DB write rollback yoxlanılıb. UI-da əməl və növbəti addım göstərilir. |

## Xarici qəbul şərtləri

1. OCR müqayisəsi üçün `15_9_F_14_2008_06_14.pdf`, `15_9_19_A_1997_07_26.pdf` və `15_9_F_10_2009_04_12.pdf` orijinalları lazımdır. Real OCR qəbulu üçün ən az 20 icazəli fayl təqdim edin. Başlanğıc nümunə 10 scan-only və 10 hybrid PDF, ən az üç fərqli şablon, aşağı keyfiyyət, gecə yarısı əməliyyatı və əlavə cədvəl variantlarını ehtiva etməlidir. Hər fayl üçün səhifə, quyu, dövr, əməliyyat sətri, seçilmiş xana, vahid və say anotasiya edilməlidir.
2. Plot üçün hər ailədən ən az 10 ekspert-annotasiyalı şəkil, ox vahidləri, mümkün qeyri-xətti şkala və piksel nöqtələri tələb olunur. SoR, pressure-time vahidi və DDR ilə plot arasında identifikasiya yalnız layihə sahibinin ilkin mənbə sənədi və ya izahı ilə təsdiqlənə bilər.
3. Canlı qəbul üçün təsdiqli staging/production DB, OIDC və hosting perimetri lazımdır. Tətbiq, media URL-ləri, backup-bərpa və restart birlikdə yoxlanmalıdır. İcazəli OpenAI/VLM qəbul testi üçün xarici ötürməyə razılıq, seçilmiş məxfilik siyasəti və provayder konfiqurasiyası lazımdır.
4. CI və canlı yayım release prosedurunda kənar icazədən asılıdır. GitHub `main`-in müşahidə olunan run-u uğursuzdur. Bu işdə həmin build-in branch-i, konfigurasiya və ya verilənlər bazası dəyişdirilməyib.
