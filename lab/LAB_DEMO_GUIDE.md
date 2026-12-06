# Air2Shell — دليل الديمو العملي (Practical Lab Demo Runbook)

> **توعية أمنية داخل بيئة معملية معزولة ومراقبة بالكامل (Isolated & Controlled Lab).**
> كل الخطوات هنا مُصمَّمة للتنفيذ على **أجهزة وشبكات تملكها أنت** وبموافقة مسبقة، داخل شبكة
> معملية مغلقة لا تتصل بأي شبكة حقيقية (الجامعة / الإنترنت العام). الهدف **تعليمي ودفاعي**:
> نُظهر كيف تحدث المشكلة الشبكية ثم كيف نكتشفها ونوقفها ونمنعها. تشغيل أي محور ضد شبكة أو
> جهاز لا تملكه أو بدون إذن صريح **مخالف قانونياً** — لا تفعل ذلك.

هذا الدليل يحوّل محاور Air2Shell الأربعة إلى ديمو عملي قابل للتشغيل، ويربط كل محور بـ:
1. **الجزء الهجومي (Offense)** — كيف تحدث المشكلة عملياً داخل المعمل.
2. **الجزء الدفاعي (Defense / Mitigation)** — كيف نرصدها ونوقفها ونمنعها عملياً.

---

## 0. قواعد السلامة وضمانات العزل (اقرأها أولاً)

قبل أي تشغيل، تأكد من الآتي — وهذه هي النقاط التي ستطمئن بها الدكتور/الجمهور:

- **عزل الشبكة:** الراوتر التجريبي والـ Evil Twin AP على نطاق IP خاص (`192.168.4.0/24`) منفصل
  تماماً. لا يوجد uplink للإنترنت أثناء المحاور الهجومية (أو uplink مُتحكَّم به فقط عند الحاجة
  لإثبات DoH/DoT في الجزء الدفاعي).
- **جهاز اختباري واحد مُصرَّح به فقط:** هاتف/لابتوب تملكه، تُعلن رقمه (MAC) للجمهور، ولا تلمس
  أي جهاز آخر في القاعة.
- **SSID تجريبي واضح:** استخدم اسماً صريحاً مثل `Lab-Awareness-Test` وليس اسم شبكة حقيقية،
  حتى لا ينضم إليه جهاز غريب بالخطأ.
- **قناة (Channel) ثابتة ومنخفضة القدرة:** قلّل قدرة الإرسال إن أمكن، لتقليل البصمة الراديوية
  خارج القاعة.
- **التنظيف التلقائي:** كل سكريبتات Air2Shell فيها `trap cleanup` يعيد حالة الكروت وجدول
  `iptables` وقيمة `ip_forward` عند الخروج. وزر **DISARM ALL** / المفتاح `s` يوقف كل شيء.
- **لا التقاط كلمات مرور حقيقية:** في محور DNS نوجّه إلى **صفحة توعوية محلية محايدة**
  (`portal.lab`)، لا نستنسخ صفحة دخول لعلامة تجارية حقيقية ولا نجمع بيانات اعتماد فعلية.

---

## 1. إعداد بيئة المعمل والمعمارية (Lab Setup & Architecture)

### 1.1 أدوار الأجهزة (Roles)

| الدور | الجهاز | الوظيفة في الديمو |
|------|--------|-------------------|
| **المحلّل / جهاز العرض (Attacker/Analyzer)** | لابتوب يشغّل Kali Linux + Air2Shell | يشغّل كل الموحدات (modules)، لوحة التحكم على `:8080`، وتحليل الحزم |
| **الراوتر التجريبي (Lab Router)** | راوتر/AP مخصص للمعمل | يمثّل "الشبكة الموثوقة" في محور ARP/LAN (أو يُستبدل بالـ Evil Twin في محور اللاسلكي) |
| **كارت الشبكة الخارجي (External NIC)** | USB Wi-Fi يدعم **Monitor Mode + Injection** (مثل شرائح Atheros/Ralink/MediaTek) | وضع المراقبة، الـ deauth، وبثّ الـ Evil Twin AP |
| **الجهاز الاختباري (Victim/Test Device)** | هاتف Android مُصرَّح به | "الضحية" الذي ينضم للشبكة التجريبية ونُظهر عليه الأثر |

### 1.2 التوصيل الآمن (Wiring & Isolation)

```
            [ Lab Router ]  (SSID: Lab-Trusted, 192.168.4.0/24, NO internet uplink)
                  │  (Ethernet أو Wi-Fi معملي)
          ┌───────┴────────┐
   [ Kali Analyzer ]   [ Test Phone ]
     │  eth0 = LAN معملي
     │  wlan0 (USB NIC) = Monitor / Evil Twin AP
     └── لوحة التحكم: http://127.0.0.1:8080
```

خطوات التجهيز الآمن:

1. **افصل أي اتصال بشبكة حقيقية** على جهاز Kali (أوقف الـ Wi-Fi الداخلي المتصل بالجامعة):
   ```bash
   nmcli radio wifi off          # يوقف أي اتصال Wi-Fi حقيقي مؤقتاً
   # (نُعيد تفعيله فقط عند الحاجة لإثبات DoH في الجزء الدفاعي)
   ```
2. **ثبّت الأدوات المطلوبة** (مرة واحدة):
   ```bash
   sudo apt update
   sudo apt install -y aircrack-ng hostapd dnsmasq dsniff iw iproute2 \
                       iptables jq tcpdump wireshark android-tools-adb scrcpy
   ```
3. **وصّل كارت الـ USB** وتأكد أنه ظهر ويدعم Monitor Mode:
   ```bash
   iw dev                         # اعرف اسم الكارت (مثلاً wlan0)
   iw list | grep -A8 "Supported interface modes"   # لازم تشوف "monitor"
   ```
4. **شغّل Air2Shell** (كـ root) — يبدأ الـ daemon ولوحة التحكم ويفتح مساحة tmux:
   ```bash
   cd lab
   sudo ./air2shell.sh            # أو: sudo ./air2shell.sh --menu
   ```
5. **اضبط `config.env`** من اللوحة (مفتاح `i` لاختيار الكارت، `t` لفحص/قفل الهدف) أو يدوياً:
   ```bash
   LAB_IFACE="eth0"          # الـ LAN المعملي (لمحور ARP)
   MON_IFACE="wlan0"         # كارت الـ USB (مراقبة/Evil Twin)
   WAN_IFACE="eth0"          # uplink للـ NAT إن لزم
   TARGET_SSID="Lab-Awareness-Test"
   TARGET_CHANNEL="6"
   DNS_TARGET_DOMAIN="portal.lab"
   DNS_LOCAL_IP="192.168.4.1"
   ```

### 1.3 اختبار الجاهزية

```bash
# من اللوحة: مفتاح d (Dependencies) — يوضح الموجود/الناقص
# أو مباشرة:
curl -s http://127.0.0.1:8080/api/system/dependencies | jq .
```

---

## 2. محور DNS — التوجيه العملي والدفاع (DNS Redirection & Defense)

**الفكرة التعليمية:** في شبكة غير مؤمَّنة، من يتحكم في خادم DNS يتحكم في وجهتك. نُثبت ذلك
بتوجيه نطاق اختباري محلي، ثم نُظهر كيف يكسر DNS المشفّر و HTTPS هذا الهجوم.

### 2.1 الجزء الهجومي — توجيه نطاق اختباري لصفحة توعوية محلية

1. جهّز صفحة التوعية المحلية (تظهر للطالب بدلاً من الموقع المطلوب):
   ```bash
   # صفحة محايدة بسيطة تشرح "أنت على شبكة غير موثوقة" — ليست استنساخ أي موقع حقيقي
   echo '<h1>⚠️ LAB AWARENESS PAGE</h1>
   <p>لو دي كانت شبكة حقيقية، كان ممكن حد يوجّهك لصفحة مزيفة. استخدم HTTPS و DNS مشفّر.</p>' \
     | sudo tee /var/www/portal.lab/index.html
   ```
2. شغّل خدمة DNS المعملية (تحجز 53، تُوقف `systemd-resolved` مؤقتاً وتعيده عند الخروج):
   ```bash
   sudo DNS_TARGET_DOMAIN=portal.lab DNS_LOCAL_IP=192.168.4.1 \
        bash 03-dns-lab/dns_lab_setup.sh
   # أو من اللوحة: module رقم 6 (dns_service)
   ```
   ما يفعله السكريبت: يولّد `dnsmasq` scoped يحتوي:
   `address=/portal.lab/192.168.4.1` + upstream (`8.8.8.8`, `1.1.1.1`) للباقي، ويسجّل كل
   استعلام في `outputs/dns/dnsmasq_queries.log` ويبثّه حياً للوحة.
3. **الإثبات أمام الجمهور** — من الجهاز الاختباري (الموجّه لـ DNS المعمل):
   ```bash
   dig portal.lab @192.168.4.1        # سيرجع 192.168.4.1 (الوجهة المزيفة)
   # افتح http://portal.lab في المتصفح → تظهر صفحة التوعية بدل الموقع الحقيقي
   ```
   اعرض على اللوحة قسم **DNS INJECTION & SPOOFER** وهو يلتقط الاستعلام حياً.

### 2.2 الجزء الدفاعي العملي (Defense & Detection)

أظهر الفرق بين الاستجابة غير المحمية والاستجابة الموثوقة:

1. **المقارنة المباشرة** — نفس النطاق عبر DNS المعمل مقابل resolver موثوق:
   ```bash
   dig +short portal.lab @192.168.4.1     # 192.168.4.1  (مُوجَّه / untrusted)
   dig +short example.com @192.168.4.1    # يُمرَّر — لكن المهاجم يراه ويستطيع تزويره
   ```
2. **DNS المشفّر (DoH / DoT)** — الاستعلام لا يمرّ عبر resolver المهاجم أصلاً:
   ```bash
   # DoH عبر cloudflared (الطلب داخل HTTPS → المهاجم لا يراه ولا يزوّره)
   sudo apt install -y cloudflared
   cloudflared proxy-dns --port 5353 --upstream https://1.1.1.1/dns-query &
   dig +short portal.lab @127.0.0.1 -p 5353   # يرجع NXDOMAIN/الصحيح، لا 192.168.4.1

   # DoT يدوياً للمقارنة:
   kdig -d @1.1.1.1 +tls-ca +tls-host=cloudflare-dns.com portal.lab
   ```
   على الهاتف: فعّل **Private DNS** (Android) = `dns.google` أو `1dot1dot1dot1.cloudflare-dns.com`
   وأعد المحاولة — التوجيه المعملي يفشل. هذه هي الرسالة الدفاعية.
3. **HTTPS / التحقق من الشهادة** — حتى لو نجح التوجيه، الـ TLS يكشفه:
   - افتح `https://` بدل `http://`: المتصفح يرفض لأن شهادة `192.168.4.1` لا تطابق النطاق
     (خطأ `NET::ERR_CERT_COMMON_NAME_INVALID`). علّم الطلاب: **لا تتجاوز تحذير الشهادة أبداً.**
4. **DNSSEC** — اشرح أن السجلات الموقّعة تمنع التلاعب بالاستجابة على مستوى البروتوكول:
   ```bash
   dig +dnssec cloudflare.com @1.1.1.1    # لاحظ علم "ad" (authenticated data) في الرد
   ```
5. **الرصد (Detection):** غيّر الاستجابة أمامهم وراقب التغير في سجل الاستعلامات المعملي
   (اللوحة)، واشرح أن تغيّر IP لنطاق معروف فجأة = مؤشر تلاعب.

**الخلاصة الدفاعية:** DoH/DoT + HTTPS + عدم تجاوز تحذيرات الشهادات + DNSSEC = الهجوم يفشل.

---

## 3. محور اللاسلكي — نقطة الوصول الوهمية والدفاع (Wireless Rogue AP / Evil Twin)

**الفكرة التعليمية:** الأجهزة تثق تلقائياً بأي شبكة بنفس الاسم (SSID). نُظهر كيف تُبنى نقطة
وصول مفتوحة مزيفة داخل المعمل، ثم كيف يمنعها التشفير الحديث وإدارة الاتصال التلقائي.

> **تقييد صارم:** الـ deauth وبثّ الـ Evil Twin يتمّان **فقط** على الـ SSID التجريبي الخاص
> بالمعمل وعلى الجهاز الاختباري المُعلَن. لا تستهدف أي BSSID حقيقي.

### 3.1 الجزء الهجومي — فحص لاسلكي + AP اختباري

1. **فحص البيئة اللاسلكية** (Recon) — من اللوحة module رقم 2 (`wifi_stream`) أو:
   ```bash
   # وضع المراقبة لرؤية الشبكات والإطارات (بدون إرسال)
   sudo airmon-ng start wlan0        # ينشئ wlan0mon
   sudo airodump-ng wlan0mon         # اعرض الشبكات/العملاء — حدّد AP المعمل فقط
   ```
2. **بثّ نقطة الوصول الاختبارية المفتوحة** (Open Awareness AP + DHCP):
   ```bash
   sudo TARGET_SSID="Lab-Awareness-Test" TARGET_CHANNEL=6 \
        bash 02-evil-twin-mitm/evil_twin_dhcp.sh
   # أو من اللوحة: module رقم 5 (evil_twin)
   ```
   ما يفعله: `hostapd` AP مفتوح على `192.168.4.1` + `dnsmasq` DHCP (نطاق
   `192.168.4.50-150`)، ويسجّل كل جهاز ينضم (MAC/IP/hostname) في اللوحة. لو فشل `hostapd`
   يسقط تلقائياً إلى `airbase-ng` على `at0`.
3. **(اختياري) مفهوم الـ Deauthentication** — اشرحه نظرياً، وإن أردت إثباتاً عملياً فليكن
   ضد جهازك الاختباري وشبكة المعمل فقط (module `frame_runner`). الرسالة: الإطارات الإدارية
   (management frames) غير المشفّرة يمكن انتحالها لفصل العميل ودفعه للانضمام للـ AP المزيف.

### 3.2 الجزء الدفاعي العملي (Defense & Detection)

1. **رصد التوأم الشرير (Evil Twin Detection):** نفس SSID بـ BSSID مختلف أو تشفير مختلف =
   إنذار.
   ```bash
   # راقب كل الـ BSSIDs التي تعلن نفس الـ SSID:
   sudo airodump-ng wlan0mon --essid "Lab-Awareness-Test"
   # ظهور BSSID ثانٍ لنفس الاسم = مؤشر Rogue AP
   ```
2. **WPA3 / WPA2-Enterprise:** على شبكة مشفّرة حديثة، لا يستطيع الـ AP المفتوح المزيف انتحال
   الهوية بنجاح (العميل يفشل في الـ handshake / التحقق من الخادم). اعرض محاولة انضمام تفشل.
3. **802.11w (Protected Management Frames / PMF):** يمنع هجمات الـ deauth لأنه يوقّع الإطارات
   الإدارية. اشرح أنه إلزامي في WPA3.
4. **إدارة الاتصال التلقائي (Auto-Join):** على الهاتف — **احذف الشبكات المفتوحة المحفوظة**
   وأوقف "Auto-connect to open networks". اعرض الإعداد عملياً على الجهاز الاختباري.
5. **الاعتماد على شبكات موثوقة + VPN:** على شبكة عامة، VPN يُعمّي كل الحركة فوق الـ AP المزيف.

**الخلاصة الدفاعية:** WPA3 + PMF (802.11w) + إيقاف الانضمام التلقائي + التحقق من BSSID + VPN.

---

## 4. محور الشبكة المحلية — ARP وتحليل الحركة والدفاع (LAN / ARP Defense)

**الفكرة التعليمية:** بروتوكول ARP بلا مصادقة؛ من يزوّر ربط IP↔MAC يصبح في منتصف الاتصال.
نُظهر الاعتراض ثم نُظهر كيف يكشفه الرصد ويمنعه DAI و TLS.

### 4.1 الجزء الهجومي — ARP Spoofing + تحليل بـ Wireshark

1. **افتح Wireshark** على الـ LAN المعملي قبل أي شيء (لرؤية الـ ARP والتدفق):
   ```bash
   sudo wireshark -i eth0 -k -f "arp or ip"   # أو استخدم فلتر العرض: arp
   ```
2. **فعّل التوجيه و NAT** حتى يبقى اتصال الضحية حياً أثناء الاعتراض:
   ```bash
   sudo LAB_IFACE=eth0 WAN_IFACE=eth0 bash 02-evil-twin-mitm/net_forward_setup.sh
   # أو من اللوحة: module رقم 0 (net_forward)
   ```
3. **شغّل ARP Spoofing ثنائي الاتجاه** ضد الجهاز الاختباري والبوابة (داخل المعمل فقط):
   ```bash
   sudo LAB_IFACE=eth0 TARGET_CLIENT_IP=192.168.4.50 GATEWAY_IP=192.168.4.1 \
        bash 05-arp-spoof-lab/arp_spoof_setup.sh
   # أو من اللوحة: module رقم 8 (arp_spoof) — قسم ARP TOXIC POISON
   ```
   ما يفعله: يبثّ ردود ARP مزيفة تربط IP البوابة بـ MAC المهاجم (والعكس)، ويسجّل جدول الجيران
   حياً. في Wireshark سيرى الطلاب رسائل ARP reply متكررة وتغيّر MAC المرتبط بالـ IP.
4. **ما الذي يُرى وما لا يُرى:** أظهر أن حركة **HTTP** (نص صريح) مقروءة، بينما **HTTPS/TLS**
   تظهر مشفّرة — وهذه نقطة التحويل للدفاع.

### 4.2 الجزء الدفاعي العملي (Defense & Detection)

1. **رصد تغيّر ربط IP↔MAC:**
   ```bash
   arp -a                              # قبل وبعد: لاحظ أن MAC البوابة تغيّر إلى MAC المهاجم
   sudo apt install -y arpwatch
   sudo arpwatch -i eth0               # ينبّه عند "changed ethernet address" (flip-flop)
   ```
2. **Static ARP** (لجهاز حسّاس — الدفاع اليدوي):
   ```bash
   sudo arp -s 192.168.4.1 <MAC-البوابة-الحقيقي>   # ربط ثابت يتجاهل الردود المزيفة
   ```
3. **Dynamic ARP Inspection (DAI):** اشرح أنه على السويتش المُدار يتحقق من كل ARP مقابل جدول
   DHCP snooping ويُسقط المزيّف. (مفهوم Enterprise — يُعرض كشريحة/شرح إن لم يتوفر سويتش مُدار).
4. **تشفير طبقة النقل (TLS/HTTPS):** أعد فتح موقع `https://` أثناء الهجوم — المهاجم في المنتصف
   لكنه لا يقرأ المحتوى. الرسالة: **ARP spoofing يضعه في الطريق، لكن TLS يحرمه من القراءة.**
5. **إيقاف نظيف:** `s` / DISARM ALL — يعيد `ip_forward` ويشفي جدول ARP ويزيل قواعد `iptables`.

**الخلاصة الدفاعية:** DAI + DHCP snooping + Static ARP للحسّاس + arpwatch للرصد + HTTPS/TLS + VPN.

---

## 5. محور المحاكاة — عرض شاشة الجهاز (Simulation: Device View)

> **يُقدَّم صراحةً كـ "محاكاة عرض (Simulation)"** لتوضيح *الأثر* (ماذا يعني أن يصل أحد لجهازك)،
> وليس استغلال ثغرة حقيقية. الربط هنا عبر **ADB + scrcpy** على جهاز تملكه وفعّلت عليه تصحيح
> USB بنفسك — أي بموافقتك الكاملة.

```bash
# ربط وعرض شاشة الجهاز الاختباري محلياً (مع إطفاء الشاشة الفعلية لأغراض العرض فقط)
bash 04-device-view/device_link.sh        # scrcpy mirror
# أو من اللوحة: ADB SCREEN MIRROR
```

**ما تقوله للجمهور (مهم):** "هذا الجزء محاكاة توضيحية بإذن مُسبق على جهازي عبر أدوات تصحيح
معروفة (ADB)، وليس اختراقاً عن بُعد. الفرق أن الاختراق الحقيقي يتطلب ثغرة أو منح صلاحية عن
غير قصد — ودوري أن أوضح لكم كيف تتجنبوا منح تلك الصلاحيات." ثم انتقل للمحاور الحية (DNS/ARP)
التي تُثبت المفاهيم الشبكية فعلياً.

---

## 6. سيناريو إدارة الديمو أمام الحضور (Demo-Day Runbook)

### 6.1 الترتيب المُوصى به (Kill-chain تعليمي)

1. **افتتاح (2 دقيقة):** محور المحاكاة (قسم 5) — "هذا ما قد يحدث" لجذب الانتباه، مع التأكيد
   أنها محاكاة.
2. **كيف تُجرّ إلى الشبكة:** محور اللاسلكي / Evil Twin (قسم 3).
3. **بعد الاتصال، كيف تُوجَّه:** محور DNS (قسم 2).
4. **كيف تُراقَب حركتك محلياً:** محور ARP/LAN (قسم 4).
5. **الختام الدفاعي:** جدول الوقاية الموحّد (قسم 8) — يخرج الحضور بخطوات عملية.

### 6.1.1 التسلسل الآمن من التعارض (Conflict-Safe Sequencing)

هذا المعمل يعمل على **كارت لاسلكي واحد** (في `config.env`: `LAB_IFACE = MON_IFACE = wlan0`).
يعني وضع المراقبة (Monitor) ووضع نقطة الوصول (AP/hostapd) والقراءة المُدارة (managed nl80211)
لا يمكن أن يتشاركوا نفس الكارت في آنٍ واحد. المحرّك يتكفّل بهذا تلقائياً، فلا حاجة للدخول
والخروج المتكرر أو لإعادة التشغيل من الصفر:

- **محلّل تعارض الراديو (`core/process_manager.py`):** لكل module دورٌ على الراديو
  (`radio_role`: monitor / ap / managed). عند تشغيل أي module يمسك الراديو، يوقف المحرّك
  تلقائياً أي module آخر يشغل نفس الكارت — **في الاتجاهين**. تشغيل الاستطلاع يوقف الـ AP،
  وتشغيل الـ AP يوقف الاستطلاع. فيمكن الضغط على الأزرار بأي ترتيب دون اصطدام أو تعليق.
  (عند توفّر كارتين فعلاً، يبقى المراقبة على كارت والـ AP على كارت فيتعايشان.)
- **حارس `ip_forward` المشترك بعدّاد مرجعي (`core/ip_forward_guard.sh`):** الوحدتان
  `net_forward` (⑤) و`arp_spoof` (④) تحتاجان تمرير الحزم مُفعّلاً. الحارس يحفظ القيمة الأصلية
  **مرة واحدة** ويعيدها فقط عندما تخرج **آخر** وحدة — فلا تنقطع حركة الضحية مهما كان ترتيب
  الإيقاف. (قبل هذا الإصلاح، إيقاف `net_forward` أولاً كان يُطفئ التمرير ويقطع MITM الخاص
  بـ `arp_spoof`.)
- **تقسيم منافذ dnsmasq:** `evil_twin` يشغّل dnsmasq بـ `port=0` (DHCP فقط)، بينما
  `dns_service` يملك المنفذ `:53` وحده — فيعملان معاً على نفس الواجهة `192.168.4.1` دون تعارض.

**ترتيب الضغط في اللوحة (من فوق لتحت):** الأزرار مُرقّمة ①→⑥ بنفس تسلسل البناء:
① Deauth/Beacon → ② Evil Twin (AP) → ③ DNS Spoofer (فوق الـ AP) → ④ ARP Poison (LAN) →
⑤ NAT Routing (LAN) → ⑥ ADB Screen Mirror (الأثر).

**تشغيل كسول (Lazy launch):** عند الإقلاع **لا يعمل أي module تلقائياً** — كل واحد يبدأ فقط
لما تشغّله أنت، فمستحيل حاجة تشتغل من غير قصد وتخرّب شغل جارٍ (مثلاً DNS/NAT يطلعوا لوحدهم
ويقطعوا التقاطاً حياً). لو عايز الاستطلاع (`wifi_stream`) يبدأ مع الإقلاع، صدّر
`AIR2SHELL_AUTOSTART=1`. وبما إن DNS يربط `192.168.4.1:53` فقط، فمحلّل الهوست على `127.0.0.53`
يفضل شغّال ومايتقطعش إنترنت الجهاز المضيف.

### 6.2 قائمة ما قبل العرض (Pre-flight Checklist) — نفّذها قبل الحضور بساعة

```bash
# 1) الاعتماديات كلها جاهزة
curl -s http://127.0.0.1:8080/api/system/dependencies | jq '.missing_packages'

# 2) الكارت يدخل Monitor Mode
sudo airmon-ng start wlan0 && iw dev wlan0mon info | grep type   # type monitor
sudo airmon-ng stop wlan0mon                                     # أعده managed بعد الفحص

# 3) DNS: الصفحة والتوجيه يعملان
sudo DNS_TARGET_DOMAIN=portal.lab DNS_LOCAL_IP=192.168.4.1 bash 03-dns-lab/dns_lab_setup.sh &
dig +short portal.lab @192.168.4.1        # لازم 192.168.4.1
# أوقفه: s / Ctrl+C

# 4) Evil Twin يبثّ
sudo TARGET_SSID="Lab-Awareness-Test" TARGET_CHANNEL=6 bash 02-evil-twin-mitm/evil_twin_dhcp.sh &
# تأكد أن الهاتف يرى SSID ويأخذ IP من 192.168.4.x — ثم أوقفه

# 5) ARP + Wireshark يلتقطان
sudo wireshark -i eth0 -k -f "arp" &
sudo LAB_IFACE=eth0 TARGET_CLIENT_IP=192.168.4.50 GATEWAY_IP=192.168.4.1 bash 05-arp-spoof-lab/arp_spoof_setup.sh &
# تأكد من ظهور ARP replies في Wireshark — ثم DISARM ALL

# 6) إيقاف شامل نظيف قبل البدء الرسمي
# من اللوحة: x (Shutdown) — ثم أعد التشغيل نظيفاً وقت العرض
```

### 6.3 نصائح تشغيل

- افتح لوحة التحكم `http://127.0.0.1:8080` على الشاشة الكبيرة؛ كل module يظهر حياً فيها.
- شغّل **module واحد في كل مرة** واشرح أثناء عمله؛ لا تكدّس الهجمات.
- جهّز الجهاز الاختباري مشحوناً وبوضع "Private DNS = Off" بدايةً (لإظهار الهجوم) ثم فعّله
  (لإظهار الدفاع).

---

## 7. خطة الرد على الأسئلة التقنية الشائعة (Q&A Playbook)

| السؤال المتوقع | الرد المختصر |
|----------------|--------------|
| **ما الفرق بين الجزء المحاكى والأجزاء الحية؟** | محور عرض الشاشة (قسم 5) **محاكاة** بإذن عبر ADB تُظهر *الأثر*. محاور DNS/اللاسلكي/ARP **حية** وتُثبت المفاهيم الشبكية فعلياً داخل المعمل المعزول. |
| **هل هذا قانوني؟** | نعم داخل معمل معزول، على أجهزة وشبكات نملكها، بموافقة مسبقة، وبدون أي اتصال بشبكة حقيقية. |
| **هل تلتقطون كلمات مرور حقيقية؟** | لا. التوجيه إلى صفحة توعوية محايدة `portal.lab`، ولا نستنسخ صفحة دخول حقيقية ولا نجمع بيانات اعتماد. |
| **هل يؤثر الـ deauth/الـ AP على شبكة الجامعة؟** | لا — مقيّد على الـ SSID التجريبي والجهاز المُعلَن فقط، وقدرة إرسال منخفضة، داخل نطاق المعمل. |
| **لماذا HTTPS يكفي؟** | يمنع قراءة المحتوى (TLS) ويكشف التوجيه (تحذير الشهادة). ARP/DNS قد يضعان المهاجم في الطريق لكن لا يكسران التشفير. |
| **ماذا لو تجاوزت تحذير الشهادة؟** | هذا بالضبط الخطأ القاتل — نعلّم الطلاب ألا يفعلوه أبداً. |
| **كيف أحمي نفسي على شبكة عامة الآن؟** | VPN + HTTPS دائماً + Private DNS (DoH/DoT) + إيقاف الانضمام التلقائي + حذف الشبكات المفتوحة المحفوظة. |
| **كيف نكتشف هذا على شبكة مؤسسية؟** | DAI + DHCP snooping + arpwatch + كشف BSSID المكرر لنفس SSID (WIDS) + فرض WPA3/PMF. |

---

## 8. جدول الوقاية الموحّد (Consolidated Defense Recap)

| المحور | كيف يحدث الخطر | الرصد (Detection) | الوقاية (Prevention) |
|--------|----------------|-------------------|----------------------|
| **DNS** | resolver غير موثوق يزوّر الإجابة | تغيّر IP لنطاق معروف؛ سجل الاستعلامات | DoH/DoT، DNSSEC، HTTPS، عدم تجاوز تحذير الشهادة |
| **Wireless / Evil Twin** | AP مفتوح بنفس SSID + deauth | BSSID مكرر لنفس SSID (WIDS)، تغيّر التشفير | WPA3، PMF (802.11w)، إيقاف Auto-Join، VPN |
| **ARP / LAN** | ردود ARP مزيفة (IP↔MAC) | arpwatch، تغيّر MAC للبوابة | DAI + DHCP snooping، Static ARP، TLS/HTTPS، VPN |
| **Device Access (محاكاة)** | منح صلاحية/وصول عن غير قصد | مراجعة الأذونات والأجهزة المتصلة | عدم منح أذونات لمصادر غير موثوقة، قفل الشاشة، تحديثات |

---

## 9. تنظيم مخرجات الأدوات (Evidence & Output Organization)

كل أداة تُنتج دليلاً؛ ترتيبه بشكل متسق يحوّل الديمو من "عرض عشوائي" إلى **إثبات فكرة منظّم**
ثم **عرض آليات الاكتشاف والحماية**. المشروع يكتب مخرجاته تحت `outputs/`؛ ننظّمها كالتالي.

### 9.1 الهيكل المقترح للأدلة

```
lab/outputs/
├── logs/        سجلات التشغيل والأخطاء (broker_daemon.log, errors.jsonl)
├── dns/         dnsmasq_queries.log  +  dns_stream.jsonl  (استعلامات DNS الحيّة)
├── wifi/        wifi_events.jsonl, dsp_stream.jsonl  (تيليمتري الإطارات)
├── mitm/        traffic_stream.jsonl, dhcp_leases.log  (عملاء الـ Evil Twin)
├── arp/         arp_stream.jsonl  (جدول الجيران وتغيّر MAC)
└── pcap/        ← أنشئه: ملفات التقاط الحزم المنظّمة لكل تجربة
```

أنشئ مجلد أدلة مؤرّخاً لكل عرض حتى لا تختلط التجارب:

```bash
EVID="lab/outputs/pcap/$(date +%Y%m%d_%H%M)"
mkdir -p "$EVID"
```

### 9.2 التقاط منظّم لكل محور (Capture)

```bash
# محور DNS: سجل الاستعلامات ينشأ تلقائياً من dnsmasq؛ أضف pcap لطلبات :53
sudo tcpdump -i eth0 -w "$EVID/dns_demo.pcap" 'udp port 53' &

# محور ARP/LAN: التقط ARP + الحركة لإظهار الاعتراض والتشفير
sudo tcpdump -i eth0 -w "$EVID/arp_mitm.pcap" 'arp or tcp port 80 or tcp port 443' &

# محور اللاسلكي: التقط إطارات الإدارة (beacon/deauth) في وضع المراقبة
sudo tcpdump -i wlan0mon -w "$EVID/wireless_frames.pcap" \
     'type mgt subtype beacon or type mgt subtype deauth' &
```

> قاعدة التسمية: `<المحور>_<الوصف>.pcap` داخل مجلد مؤرّخ واحد لكل جلسة عرض. هذا يجعل الرجوع
> لأي دليل أمام الدكتور فورياً.

### 9.3 الربط: إثبات الفكرة ← ثم الاكتشاف والدفاع

لكل ملف دليل، اعرضه في خطوتين متتاليتين أمام الجمهور:

| المحور | ملف الدليل | ما يُثبت الفكرة | ما يُظهر الاكتشاف/الدفاع |
|--------|-----------|------------------|---------------------------|
| DNS | `dns_demo.pcap` + `dns/dnsmasq_queries.log` | استعلام `portal.lab` يرجع IP المعمل | الاستعلام نفسه عبر DoH غير مرئي/غير مزوَّر؛ `dig +dnssec` يُظهر `ad` |
| ARP | `arp_mitm.pcap` | ردود ARP مزيفة + تغيّر MAC البوابة؛ HTTP مقروء | HTTPS يظهر مشفّراً؛ `arpwatch` ينبّه بالتغيّر |
| Wireless | `wireless_frames.pcap` | beacon لنفس SSID من BSSID جديد + إطارات deauth | على WPA3/PMF: لا deauth ناجح؛ WIDS يرصد BSSID المكرر |

### 9.4 القراءة السريعة للأدلة أثناء العرض

```bash
# فلاتر عرض جاهزة في Wireshark:
#   DNS:      dns.qry.name == "portal.lab"
#   ARP:      arp.duplicate-address-detected  أو  arp.opcode == 2
#   Wireless: wlan.fc.type_subtype == 0x0c   (deauth)

# قراءة سريعة بدون واجهة:
tshark -r "$EVID/dns_demo.pcap" -Y 'dns' -T fields -e dns.qry.name -e dns.a
tshark -r "$EVID/arp_mitm.pcap" -Y 'arp.opcode==2' -T fields -e arp.src.proto_ipv4 -e arp.src.hw_mac

# تدفقات JSONL الحيّة (نفس ما تعرضه اللوحة):
tail -f lab/outputs/dns/dns_stream.jsonl | jq .
tail -f lab/outputs/arp/arp_stream.jsonl | jq 'select(.event=="arp_neighbor_entry")'
```

### 9.5 الأرشفة بعد العرض

```bash
# احزم أدلة الجلسة (مع إخفاء أي بيانات حسّاسة إن وُجدت) للتسليم/التوثيق
tar -czf "lab/outputs/pcap/demo_evidence_$(date +%Y%m%d).tar.gz" "$EVID"
```

> ملاحظة: مجلد `outputs/` مُستبعَد من git (`.gitignore`). احتفظ بالأدلة المهمة في أرشيف منفصل
> خارج المستودع إن أردت تسليمها.

---

## 10. المكونات المشغّلة والتكامل الحي (Active Services & Live Integration)

هذا القسم يوضّح **الخدمات التي تعمل فعلياً** في كل محور (وليس أدوات المراقبة فقط)، وكيف
تتكامل لتظهر للجمهور كعرض واحد مترابط **بدون فوضى نوافذ**.

### 10.1 نموذج التنسيق (Orchestration Model)

Air2Shell لا يترك كل خدمة في نافذة طرفية منفصلة. بدلاً من ذلك:

- **`collector-ui/stream_broker.py`** (daemon واحد) هو المنسّق المركزي.
- **`core/process_manager.py`** يشغّل كل module كعملية فرعية مُدارة مع **watchdog** (إعادة
  تشغيل/رصد السقوط)، ويلتقط مخرجاتها.
- كل خدمة تكتب **JSONL** موحّد → يبثّه الـ broker عبر **SSE (`/events`)** و **WebSocket
  (`:8081`)** → تعرضه **لوحة التحكم الواحدة** (`http://127.0.0.1:8080`) كبطاقات حيّة.
- **`core/kill_chain.py`** (`/api/campaign/start`) ينسّق تشغيل عدة خدمات بالتسلسل كـ "حملة"
  واحدة بضغطة زر.

**النتيجة للعرض:** شاشة واحدة على البروجيكتر (اللوحة) + مساحة tmux اختيارية تفتح HUD لكل
module تلقائياً. تعرض **module واحد في كل مرة**؛ الإيقاف الموحّد عبر `s` / **DISARM ALL**.

### 10.2 محور اللاسلكي — حزمة الخدمات المتزامنة

الـ module `lab_demo` (`01-wifi-lab/run_lab_demo.sh`) يشغّل ويزامن هذه الخدمات معاً:

| الخدمة | الدور الحي | المخرج |
|--------|-----------|--------|
| `hostapd` (عبر `evil_twin_dhcp.sh`) | بث نقطة الوصول الاختبارية | `outputs/logs/evil_twin_dhcp.log` |
| `dnsmasq` (DHCP، `port=0`) | توزيع العناوين + تسجيل الأجهزة المنضمة | `outputs/mitm/dhcp_leases.log` |
| `aireplay-ng --deauth` | فصل/توجيه الاتصال التجريبي (المعمل فقط) | `outputs/logs/aireplay.log` |
| `dsp_air_stream.py` / لاقط الإطارات | تيليمتري الإطارات حياً | `outputs/wifi/demo_frames.jsonl` |
| متتبّع القناة (channel tracker) | يعيد تشغيل AP+Deauth تلقائياً لو غيّر الهدف قناته | حدث `channel_hopped` في JSONL |

**العرض الحي:** قسم **عملاء متصلون / DHCP leases** على اللوحة يُظهر كل جهاز ينضم (MAC/IP/
hostname) لحظة بلحظة. التشغيل: اضغط module رقم 4 (`lab_demo`) أو `run_lab_demo.sh`.
**ثم الدفاع:** WPA3/PMF يمنع الـ deauth، و WIDS يرصد BSSID المكرر (قسم 3.2).

### 10.3 محور DNS — خدمة الاستجابة + سيرفر البورتال

| الخدمة | الدور الحي | المخرج |
|--------|-----------|--------|
| `dnsmasq` (port 53، `address=/portal.lab/IP`, `log-queries`) | يستقبل استعلامات DNS ويوجّه النطاق الاختباري | `outputs/dns/dnsmasq_queries.log` + `dns_stream.jsonl` |
| `stream_broker.py` (سيرفر البورتال) | يخدم الصفحة التوعوية عند مطابقة الـ Host للنطاق أو على `/cloned` | `outputs/dns/cloned_portal.html` |
| `/api/dns/submit` | يسجّل أي طلب/إدخال من صفحة التوعية | `outputs/dns/dns_submissions.jsonl` |

**التكامل:** الجهاز الاختباري يأخذ DNS = `192.168.4.1` (من DHCP) → يطلب `portal.lab` →
`dnsmasq` يردّ بـ IP المعمل → المتصفح يفتح البورتال الذي يخدمه الـ broker.

> **ملاحظة بورت:** ليُفتح `http://portal.lab` على البورت القياسي 80 بسلاسة، شغّل الـ broker
> على 80: `sudo python3 collector-ui/stream_broker.py --host 0.0.0.0 --port 80` — أو وجّه
> الطلاب إلى `http://portal.lab:8080`.

**العرض الحي:** قسم **DNS INJECTION & SPOOFER** على اللوحة يعرض الاستعلامات والطلبات.
**ثم الدفاع:** DoH/DoT يُخفي الاستعلام، و HTTPS يكشف عدم تطابق الشهادة (قسم 2.2).

### 10.4 محور LAN / ARP — خدمات التوجيه والاعتراض

| الخدمة | الدور الحي | المخرج |
|--------|-----------|--------|
| `net_forward_setup.sh` | `ip_forward=1` + `iptables` FORWARD + `MASQUERADE` (يبقي الضحية متصلة) | `outputs/mitm/forward_setup.log` |
| `arpspoof` (عبر `arp_spoof_setup.sh`) | تزوير ARP ثنائي الاتجاه (المعمل فقط) | `outputs/arp/arp_spoof.log` |
| لاقط الجيران (`ip neigh`) | يبثّ جدول ARP وتغيّر MAC حياً | `outputs/arp/arp_stream.jsonl` |
| `tcpdump` (عبر `mitm_stream.sh`) | ملخّص الحزم + حالة الجيران سطراً بسطر | `outputs/mitm/traffic_stream.jsonl` |

**التكامل:** شغّل `net_forward` (module 0) أولاً لإبقاء اتصال الضحية، ثم `arp_spoof`
(module 8)، ثم `mitm_stream` (module 9) للعرض — كلها تبثّ للوحة في قسمي **ARP TOXIC POISON**
و **OBSERVED HOSTS**.
**ثم الدفاع:** `arpwatch` ينبّه بتغيّر MAC، Static ARP/DAI يمنع، و TLS يحرم المهاجم من القراءة
(قسم 4.2).

### 10.5 تشغيل منظّم بدون فوضى نوافذ (Clean Run Recipe)

1. **منصة واحدة:** اعرض اللوحة `http://127.0.0.1:8080` على البروجيكتر — كل خدمة = بطاقة حيّة.
2. **module واحد في كل مرة:** اضغط الزر، اشرح أثناء عمله، ثم انتقل — لا تكدّس.
3. **الحملة المدمجة (اختياري):** زر **EXECUTE KILL-CHAIN** يشغّل تسلسل اللاسلكي كاملاً بضغطة.
4. **tmux HUD:** يفتح نافذة ملوّنة لكل module تلقائياً لمن يريد رؤية الـ raw logs — دون فتحها
   يدوياً.
5. **إعادة الضبط الفورية:** `s` / **DISARM ALL** يوقف كل الخدمات ويعيد الشبكة نظيفة بين
   التجارب.

---

### مراجع سريعة للأوامر داخل المشروع

- تشغيل كامل: `sudo ./air2shell.sh` — لوحة `http://127.0.0.1:8080`
- إيقاف شامل نظيف: المفتاح `x` / `DISARM ALL` / `stream_broker.py --stop-daemon`
- السكريبتات المفردة: `03-dns-lab/dns_lab_setup.sh` · `02-evil-twin-mitm/evil_twin_dhcp.sh` ·
  `05-arp-spoof-lab/arp_spoof_setup.sh` · `02-evil-twin-mitm/net_forward_setup.sh` ·
  `04-device-view/device_link.sh`
- التفاصيل المعمارية الكاملة: انظر `README.md`.
- سياق المشروع الدائم (طبيعته، بيئة العزل، منهجية الهجوم/الدفاع): انظر `../CLAUDE.md`.
