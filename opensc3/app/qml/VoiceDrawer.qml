import QtQuick

// CHANGE VOICE drawer: six factory preset tiles routed through sc3.applyVoice(slug),
// expanded user voices CRUD (save without tier gate, duplicate, rename, TOML export/import,
// 2-step delete confirm), 2D Pitch x Formant pad, and tabbed FX rack (Spatial / Mod).
Drawer {
    id: drawer
    required property QtObject sc3
    property real dragPitch: 100
    property real dragFormant: 100
    property bool padDragging: false
    property bool vcClassicMode: false
    property string fxTab: "spatial"          // "spatial" | "mod"
    property string voiceNameInput: ""
    property string renameSlug: ""
    property string renameTitleInput: ""
    property string confirmDeleteSlug: ""
    property bool importOpen: false
    property string importSlugInput: ""
    property string importTomlInput: ""
    property string importError: ""
    property string statusBanner: ""

    Timer {
        id: bannerTimer
        interval: 2600
        repeat: false
        onTriggered: drawer.statusBanner = ""
    }
    function showBanner(msg) {
        drawer.statusBanner = msg;
        bannerTimer.restart();
    }

    function t(k, fallback) {
        void(drawer.sc3.lang);
        const s = drawer.sc3 && drawer.sc3.tr ? drawer.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }
    readonly property bool isEn: drawer.sc3 && drawer.sc3.lang === "en"

    title: t("voice.title", "CHANGE VOICE")
    subtitle: t("voice.subtitle", "Конструктор голоса")
    collapseText: t("common.collapse", "Свернуть")
    bodyHeight: 456

    readonly property var dsp: sc3.dsp || ({})
    readonly property var fx: dsp.voiceFx || null
    readonly property var voiceData: dsp.voices && dsp.voices.factory ? dsp.voices.factory : null
    readonly property var mockOwn: dsp.voices && dsp.voices.own ? dsp.voices.own : null
    readonly property var userVoices: sc3.voices && sc3.voices.length > 0 ? sc3.voices : (mockOwn || [])
    readonly property var customVoiceList: (userVoices || []).filter(v => v && !v.builtin)
    readonly property bool voiceKnown: !(sc3.unknown && sc3.unknown.voice === true)
    readonly property string voiceKey: voiceKnown ? sc3.voice : ""
    readonly property bool isFull: sc3.connected && !sc3.frozen && sc3.writeTier === "dsp_full"
    readonly property int cpuPct: sc3.dspLoadPct !== undefined ? sc3.dspLoadPct : -1
    readonly property int cpuCeiling: (sc3.config && sc3.config.safety && sc3.config.safety.cpu_ceiling_pct) || 92

    note: !sc3.connected ? t("link.disconnected", "отключён")
        : sc3.frozen ? t("header.frozen", "Запись в SC3 заблокирована")
        : sc3.writeTier !== "dsp_full"
          ? t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
          : t("voice.mutex_note", "Автотюн нельзя включать одновременно со сдвигом высоты или изменением голоса.")

    Component.onCompleted: {
        if (sc3 && sc3.requestSectionNodes && (!fx || !fx.echo || !fx.reverb))
            sc3.requestSectionNodes("voice");
    }

    // Physical chassis silkscreen labels kept English; preset payloads live in profiles.VOICE_PRESETS.
    readonly property var factory: [
        { key: "Male", slug: "male", name: t("voice.preset.male", "Мужской") },
        { key: "Female", slug: "female", name: t("voice.preset.female", "Женский") },
        { key: "Robot", slug: "robot", name: t("voice.preset.robot", "Робот") },
        { key: "Monster", slug: "monster", name: t("voice.preset.monster", "Монстр") },
        { key: "Baby", slug: "baby", name: t("voice.preset.baby", "Ребёнок") },
        { key: "Elder", slug: "elder", name: t("voice.preset.elder", "Пожилой") }
    ]
    readonly property var quickPresets: [
        { slug: "clear", label: t("voice.preset.clear", "Обычный") },
        { slug: "hall", label: t("voice.preset.hall", "Зал") },
        { slug: "radio_fx", label: t("voice.preset.radio_fx", "Рация") }
    ]

    function dataOf(key) {
        const d = voiceData ? voiceData[key] : undefined;
        return d && d.pitch !== undefined && d.formant !== undefined ? d : null;
    }
    function fmtNum(v, digits) {
        const s = Number(v || 0).toFixed(digits);
        return isEn ? s : s.replace(".", ",");
    }
    function st(v) {
        const n = Number(v || 0);
        const s = fmtNum(Math.abs(n), n % 1 ? 1 : 0);
        return (n > 0 ? "+" : n < 0 ? "−" : "±") + s + " " + t("unit.st", "пт");
    }
    function sendPatch(changes) {
        if (!isFull || !sc3 || !sc3.patchParams) return;
        sc3.patchParams(changes);
    }
    function makeSlug(title) {
        const raw = (title || "").toLowerCase().replace(/[^a-z0-9_-]+/g, "_").replace(/^_+|_+$/g, "");
        return raw !== "" ? raw.slice(0, 32) : ("custom_" + Math.floor(Date.now() / 1000));
    }
    function nextVoiceSlug(baseSlug) {
        const existing = {};
        for (let i = 0; i < customVoiceList.length; ++i) {
            const v = customVoiceList[i];
            const sl = String((v && (v.name || v.slug || v.action)) || "");
            if (sl) existing[sl] = true;
        }
        const root = String(baseSlug || "voice").slice(0, 40);
        let cand = root + "_copy";
        let idx = 2;
        while (existing[cand] && idx < 100) {
            cand = root + "_copy_" + idx;
            idx += 1;
        }
        return cand.slice(0, 48);
    }

    // Current pad coordinates (vcpro 0x88 or vc 0x87 50..200 %, or pitch -12..+12 semitones mapped onto 50..200)
    readonly property bool hasVcPro: !!(fx && fx.vcpro)
    readonly property bool hasVc: !!(fx && fx.vc)
    readonly property bool useClassicVc: (vcClassicMode && hasVc) || (!hasVcPro && hasVc)
    readonly property bool hasPitch: !!(fx && fx.pitch)
    readonly property real padPitch: padDragging ? dragPitch
        : useClassicVc ? Number(fx.vc.pitch !== undefined ? fx.vc.pitch : 100)
        : hasVcPro ? Number(fx.vcpro.pitch !== undefined ? fx.vcpro.pitch : 100)
        : hasPitch ? Math.max(50, Math.min(200, 100 + Number(fx.pitch.semitones !== undefined ? fx.pitch.semitones : 0) * 4))
        : 100
    readonly property real padFormant: padDragging ? dragFormant
        : useClassicVc ? Number(fx.vc.formant !== undefined ? fx.vc.formant : 100)
        : hasVcPro ? Number(fx.vcpro.formant !== undefined ? fx.vcpro.formant : 100)
        : 100

    component Label: Text {
        color: drawer.theme.drawerDim
        font.family: drawer.theme.fontUi
        font.pixelSize: drawer.ts - 1.5
    }

    component VBtn: Rectangle {
        property string text: ""
        property bool enabledBtn: true
        property bool activeBtn: false
        property bool danger: false
        signal clicked()
        implicitWidth: vLbl.implicitWidth + 12
        implicitHeight: 22
        radius: drawer.theme.uiRadius === 0 ? 0 : 4
        opacity: enabledBtn ? 1 : 0.4
        color: activeBtn ? Qt.alpha(drawer.theme.accent, 0.2)
             : danger && vArea.containsMouse && enabledBtn ? Qt.alpha(drawer.theme.warn, 0.22)
             : vArea.containsMouse && enabledBtn ? drawer.theme.menuHover : drawer.theme.graphBg
        border.width: 1
        border.color: activeBtn ? drawer.theme.accent
                    : danger ? Qt.alpha(drawer.theme.warn, 0.65)
                    : drawer.theme.drawerCardEdge
        Text {
            id: vLbl
            anchors.centerIn: parent
            text: parent.text
            color: parent.activeBtn ? drawer.theme.accent
                 : parent.danger ? drawer.theme.warn : drawer.theme.drawerText
            font.family: drawer.theme.fontUi
            font.pixelSize: drawer.ts - 2
            font.bold: parent.activeBtn
        }
        MouseArea {
            id: vArea
            anchors.fill: parent
            enabled: parent.enabledBtn
            hoverEnabled: true
            cursorShape: parent.enabledBtn ? Qt.PointingHandCursor : Qt.ArrowCursor
            onClicked: parent.clicked()
        }
    }

    // Top DSP budget bar + tier unlock hint
    Item {
        width: drawer.innerWidth
        height: 24
        Row {
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            spacing: 10
            Text {
                text: drawer.t("voice.budget", "Бюджет DSP")
                color: drawer.theme.drawerDim
                font.family: drawer.theme.fontUi
                font.pixelSize: drawer.ts - 1.5
                anchors.verticalCenter: parent.verticalCenter
            }
            Rectangle {
                width: 150
                height: 8
                radius: 4
                color: drawer.theme.barTrack
                anchors.verticalCenter: parent.verticalCenter
                Rectangle {
                    visible: drawer.cpuPct >= 0
                    width: parent.width * Math.max(0, Math.min(1, drawer.cpuPct / 100))
                    height: parent.height
                    radius: 4
                    color: drawer.cpuPct > drawer.cpuCeiling ? drawer.theme.warn
                         : drawer.cpuPct > 85 ? drawer.theme.accent : drawer.theme.statusOk
                }
            }
            Text {
                text: drawer.cpuPct >= 0 ? (drawer.cpuPct + "% / " + drawer.cpuCeiling + "%") : "—"
                color: drawer.cpuPct > drawer.cpuCeiling ? drawer.theme.warn : drawer.theme.drawerText
                font.family: drawer.theme.fontValue
                font.pixelSize: drawer.ts - 1.5
                font.bold: true
                anchors.verticalCenter: parent.verticalCenter
            }
            Text {
                visible: drawer.statusBanner !== ""
                text: drawer.statusBanner
                color: drawer.theme.statusOk
                font.family: drawer.theme.fontUi
                font.pixelSize: drawer.ts - 1.5
                anchors.verticalCenter: parent.verticalCenter
            }
        }
        Rectangle {
            visible: drawer.sc3.writeTier !== "dsp_full"
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            height: 22
            width: lockTxt.implicitWidth + 16
            radius: 11
            color: Qt.alpha(drawer.theme.accent, 0.14)
            border.width: 1
            border.color: Qt.alpha(drawer.theme.accent, 0.5)
            Text {
                id: lockTxt
                anchors.centerIn: parent
                text: drawer.t("voice.unlock_hint", "Разблокировка: Настройки → Уровень «Полный DSP»")
                color: drawer.theme.accent
                font.family: drawer.theme.fontUi
                font.pixelSize: drawer.ts - 2
            }
        }
    }

    // Main content row
    Row {
        id: mainRow
        y: 32
        width: drawer.innerWidth
        height: drawer.bodyHeight - 32
        spacing: 12
        readonly property real inner: width - 2 * spacing

        // Column 1: 6 factory presets + expanded user voices CRUD
        Column {
            width: mainRow.inner * 0.34
            height: mainRow.height
            spacing: 10

            Card {
                id: factoryCard
                theme: drawer.theme
                width: parent.width
                height: 196
                title: drawer.t("voice.factory", "Заводские голоса")
                badge: drawer.isFull ? drawer.t("common.edit", "правка") : drawer.t("common.readonly", "просмотр")
                badgeOn: drawer.isFull

                Item {
                    Grid {
                        columns: 3
                        columnSpacing: 7
                        rowSpacing: 7
                        readonly property real cw: (factoryCard.width - 28 - 2 * columnSpacing) / 3
                        Repeater {
                            model: drawer.factory
                            delegate: Rectangle {
                                id: tile
                                required property var modelData
                                objectName: "voiceFactory-" + modelData.slug
                                readonly property bool on: modelData.key === drawer.voiceKey
                                    || (drawer.sc3.activeVoiceSlug !== undefined && drawer.sc3.activeVoiceSlug === modelData.slug)
                                readonly property var info: drawer.dataOf(modelData.key)
                                width: parent.cw
                                height: 67
                                radius: drawer.theme.uiRadius
                                color: on ? Qt.alpha(drawer.theme.accent, 0.12)
                                     : tileArea.containsMouse && drawer.isFull ? drawer.theme.menuHover
                                     : drawer.theme.graphBg
                                border.width: on ? 1.5 : 1
                                border.color: on ? drawer.theme.accent
                                            : tileArea.containsMouse && drawer.isFull ? drawer.theme.drawerDim
                                            : drawer.theme.drawerCardEdge
                                Column {
                                    x: 8
                                    y: 7
                                    width: tile.width - 20
                                    spacing: 1
                                    Text {
                                        width: parent.width
                                        elide: Text.ElideRight
                                        text: tile.modelData.name
                                        color: drawer.theme.drawerText
                                        font.family: drawer.theme.fontUi
                                        font.pixelSize: drawer.ts - 0.5
                                        font.bold: true
                                    }
                                    Text {   // chassis silkscreen (English)
                                        text: tile.modelData.key
                                        color: drawer.theme.drawerDim
                                        font.family: drawer.theme.fontPrint
                                        font.pixelSize: drawer.ts - 2
                                    }
                                    Text {
                                        visible: tile.info !== null
                                        text: tile.info ? drawer.st(tile.info.pitch) : ""
                                        color: drawer.theme.drawerFaint
                                        font.family: drawer.theme.fontValue
                                        font.pixelSize: drawer.ts - 2.5
                                    }
                                }
                                Rectangle {
                                    visible: tile.on
                                    x: tile.width - 14
                                    y: 9
                                    width: 7
                                    height: 7
                                    radius: 3.5
                                    color: drawer.theme.dotOn
                                }
                                MouseArea {
                                    id: tileArea
                                    anchors.fill: parent
                                    enabled: drawer.isFull
                                    hoverEnabled: drawer.isFull
                                    cursorShape: drawer.isFull ? Qt.PointingHandCursor : Qt.ArrowCursor
                                    onClicked: {
                                        if (drawer.sc3 && drawer.sc3.applyVoice)
                                            drawer.sc3.applyVoice(tile.modelData.slug);
                                    }
                                }
                            }
                        }
                    }
                }
            }

            Card {
                id: customVoicesCard
                theme: drawer.theme
                width: parent.width
                height: mainRow.height - 206
                title: drawer.t("voice.custom", "Свои голоса")

                Item {
                    id: uvBody
                    // Save row (no dsp_full restriction on saving a snapshot!)
                    Row {
                        id: saveRow
                        width: parent.width
                        spacing: 5
                        Rectangle {
                            width: parent.width - saveBtn.width - impToggleBtn.width - 10
                            height: 26
                            radius: drawer.theme.uiRadius === 0 ? 0 : 4
                            color: drawer.theme.graphBg
                            border.width: 1
                            border.color: nameField.activeFocus ? drawer.theme.accent : drawer.theme.drawerCardEdge
                            TextInput {
                                id: nameField
                                objectName: "voiceNameInput"
                                anchors.fill: parent
                                anchors.leftMargin: 7
                                anchors.rightMargin: 7
                                verticalAlignment: TextInput.AlignVCenter
                                color: drawer.theme.drawerText
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 1.5
                                clip: true
                                text: drawer.voiceNameInput
                                onTextEdited: drawer.voiceNameInput = text
                            }
                            Text {
                                visible: nameField.text === "" && !nameField.activeFocus
                                anchors.verticalCenter: parent.verticalCenter
                                x: 7
                                width: parent.width - 14
                                elide: Text.ElideRight
                                text: drawer.t("voice.save_placeholder", "Сохранить голос…")
                                color: drawer.theme.drawerFaint
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 1.8
                            }
                        }
                        Rectangle {
                            id: saveBtn
                            objectName: "saveVoiceBtn"
                            width: saveLbl.implicitWidth + 14
                            height: 26
                            radius: drawer.theme.uiRadius === 0 ? 0 : 4
                            opacity: drawer.voiceNameInput.trim() !== "" ? 1 : 0.45
                            color: Qt.alpha(drawer.theme.accent, 0.16)
                            border.width: 1
                            border.color: Qt.alpha(drawer.theme.accent, 0.65)
                            Text {
                                id: saveLbl
                                anchors.centerIn: parent
                                text: drawer.t("common.save", "Сохранить")
                                color: drawer.theme.accent
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 1.8
                                font.bold: true
                            }
                            MouseArea {
                                anchors.fill: parent
                                enabled: drawer.voiceNameInput.trim() !== ""
                                cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                onClicked: {
                                    const title = drawer.voiceNameInput.trim();
                                    const slug = "voice_" + drawer.makeSlug(title);
                                    if (drawer.sc3 && drawer.sc3.saveVoice)
                                        drawer.sc3.saveVoice(slug, title);
                                    drawer.voiceNameInput = "";
                                    drawer.showBanner(drawer.t("voice.save_ok", "Голос сохранён"));
                                }
                            }
                        }
                        VBtn {
                            id: impToggleBtn
                            objectName: "voiceImportOpenBtn"
                            implicitHeight: 26
                            implicitWidth: 48
                            activeBtn: drawer.importOpen
                            text: "TOML"
                            Accessible.name: drawer.t("voice.import_title", "Импорт голоса (TOML)")
                            onClicked: {
                                drawer.importError = "";
                                drawer.importOpen = !drawer.importOpen;
                            }
                        }
                    }

                    // Quick presets row
                    Row {
                        id: quickRow
                        y: saveRow.y + 31
                        width: parent.width
                        spacing: 6
                        Repeater {
                            model: drawer.quickPresets
                            delegate: Rectangle {
                                required property var modelData
                                objectName: "voiceQuick-" + modelData.slug
                                readonly property bool isActive: drawer.sc3.activeVoiceSlug !== undefined
                                    && drawer.sc3.activeVoiceSlug === modelData.slug
                                width: (parent.width - 12) / 3
                                height: 22
                                radius: drawer.theme.uiRadius === 0 ? 0 : 4
                                opacity: drawer.isFull ? 1 : 0.45
                                color: isActive ? Qt.alpha(drawer.theme.accent, 0.16)
                                     : qpArea.containsMouse && drawer.isFull ? drawer.theme.menuHover : drawer.theme.graphBg
                                border.width: 1
                                border.color: isActive || (qpArea.containsMouse && drawer.isFull)
                                              ? drawer.theme.accent : drawer.theme.drawerCardEdge
                                Text {
                                    anchors.centerIn: parent
                                    text: parent.modelData.label
                                    color: parent.isActive ? drawer.theme.accent : drawer.theme.drawerText
                                    font.family: drawer.theme.fontUi
                                    font.pixelSize: drawer.ts - 2
                                    font.bold: parent.isActive
                                }
                                MouseArea {
                                    id: qpArea
                                    anchors.fill: parent
                                    enabled: drawer.isFull
                                    hoverEnabled: true
                                    cursorShape: drawer.isFull ? Qt.PointingHandCursor : Qt.ArrowCursor
                                    onClicked: {
                                        if (drawer.sc3 && drawer.sc3.applyVoice)
                                            drawer.sc3.applyVoice(parent.modelData.slug);
                                    }
                                }
                            }
                        }
                    }

                    // Inline Rename bar
                    Row {
                        id: renameBar
                        visible: drawer.renameSlug !== ""
                        y: quickRow.y + 27
                        width: parent.width
                        height: visible ? 24 : 0
                        spacing: 4
                        Rectangle {
                            width: parent.width - 76
                            height: 24
                            radius: 4
                            color: drawer.theme.graphBg
                            border.width: 1
                            border.color: renameField.activeFocus ? drawer.theme.accent : drawer.theme.drawerCardEdge
                            TextInput {
                                id: renameField
                                objectName: "voiceRenameInput"
                                anchors.fill: parent
                                anchors.leftMargin: 6
                                anchors.rightMargin: 6
                                verticalAlignment: TextInput.AlignVCenter
                                color: drawer.theme.drawerText
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 1.8
                                clip: true
                                text: drawer.renameTitleInput
                                onTextEdited: drawer.renameTitleInput = text
                            }
                        }
                        VBtn {
                            objectName: "voiceRenameConfirmBtn"
                            implicitWidth: 44
                            implicitHeight: 24
                            activeBtn: true
                            enabledBtn: drawer.renameTitleInput.trim() !== ""
                            text: drawer.t("common.ok", "ОК")
                            onClicked: {
                                const nt = drawer.renameTitleInput.trim();
                                if (nt !== "" && drawer.sc3 && drawer.sc3.renameVoice) {
                                    drawer.sc3.renameVoice(drawer.renameSlug, nt);
                                    drawer.showBanner(drawer.t("voice.rename_ok", "Голос переименован"));
                                }
                                drawer.renameSlug = "";
                                drawer.renameTitleInput = "";
                            }
                        }
                        VBtn {
                            objectName: "voiceRenameCancelBtn"
                            implicitWidth: 24
                            implicitHeight: 24
                            text: "×"
                            onClicked: {
                                drawer.renameSlug = "";
                                drawer.renameTitleInput = "";
                            }
                        }
                    }

                    // Inline Import TOML panel
                    Rectangle {
                        id: importBox
                        objectName: "voiceImportPanel"
                        visible: drawer.importOpen
                        y: (renameBar.visible ? renameBar.y + 28 : quickRow.y + 27)
                        width: parent.width
                        height: visible ? 94 : 0
                        radius: 4
                        color: drawer.theme.drawerCard
                        border.width: 1
                        border.color: Qt.alpha(drawer.theme.accent, 0.55)
                        z: 10
                        Column {
                            x: 6
                            y: 5
                            width: parent.width - 12
                            spacing: 4
                            Row {
                                width: parent.width
                                spacing: 4
                                Rectangle {
                                    width: parent.width - impConfirmBtn.width - 4
                                    height: 20
                                    radius: 3
                                    color: drawer.theme.graphBg
                                    border.width: 1
                                    border.color: impSlugField.activeFocus ? drawer.theme.accent : drawer.theme.drawerCardEdge
                                    TextInput {
                                        id: impSlugField
                                        objectName: "voiceImportSlug"
                                        anchors.fill: parent
                                        anchors.leftMargin: 5
                                        anchors.rightMargin: 5
                                        verticalAlignment: TextInput.AlignVCenter
                                        color: drawer.theme.drawerText
                                        font.family: drawer.theme.fontValue
                                        font.pixelSize: drawer.ts - 2.5
                                        clip: true
                                        text: drawer.importSlugInput
                                        onTextEdited: {
                                            drawer.importSlugInput = text.toLowerCase();
                                            drawer.importError = "";
                                        }
                                    }
                                    Text {
                                        visible: impSlugField.text === "" && !impSlugField.activeFocus
                                        x: 5
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: drawer.t("common.slug_optional", "slug (опционально)")
                                        color: drawer.theme.drawerFaint
                                        font.family: drawer.theme.fontUi
                                        font.pixelSize: drawer.ts - 2.8
                                    }
                                }
                                VBtn {
                                    id: impConfirmBtn
                                    objectName: "voiceImportConfirmBtn"
                                    implicitHeight: 20
                                    activeBtn: true
                                    enabledBtn: drawer.importTomlInput.trim() !== ""
                                    text: drawer.t("common.import", "Импорт")
                                    onClicked: {
                                        if (!drawer.sc3 || !drawer.sc3.importVoiceToml) return;
                                        const err = drawer.sc3.importVoiceToml(drawer.importTomlInput, drawer.importSlugInput);
                                        if (err) {
                                            drawer.importError = String(err);
                                        } else {
                                            drawer.importTomlInput = "";
                                            drawer.importSlugInput = "";
                                            drawer.importError = "";
                                            drawer.importOpen = false;
                                            drawer.showBanner(drawer.t("voice.import_ok", "Голос импортирован"));
                                        }
                                    }
                                }
                            }
                            Rectangle {
                                width: parent.width
                                height: drawer.importError !== "" ? 42 : 56
                                radius: 3
                                color: drawer.theme.graphBg
                                border.width: 1
                                border.color: impTomlEdit.activeFocus ? drawer.theme.accent : drawer.theme.drawerCardEdge
                                clip: true
                                Flickable {
                                    anchors.fill: parent
                                    anchors.margins: 4
                                    contentWidth: width
                                    contentHeight: Math.max(height, impTomlEdit.paintedHeight)
                                    clip: true
                                    TextEdit {
                                        id: impTomlEdit
                                        objectName: "voiceImportEdit"
                                        width: parent.width
                                        color: drawer.theme.drawerText
                                        font.family: drawer.theme.fontValue
                                        font.pixelSize: drawer.ts - 2.5
                                        wrapMode: TextEdit.WrapAnywhere
                                        text: drawer.importTomlInput
                                        onTextChanged: {
                                            if (drawer.importTomlInput !== text) {
                                                drawer.importTomlInput = text;
                                                drawer.importError = "";
                                            }
                                        }
                                    }
                                    Text {
                                        visible: impTomlEdit.text === "" && !impTomlEdit.activeFocus
                                        text: drawer.t("voice.import_placeholder", "Вставьте TOML голоса…")
                                        color: drawer.theme.drawerFaint
                                        font.family: drawer.theme.fontUi
                                        font.pixelSize: drawer.ts - 2.5
                                    }
                                }
                            }
                            Text {
                                visible: drawer.importError !== ""
                                width: parent.width
                                elide: Text.ElideRight
                                text: drawer.importError
                                color: drawer.theme.warn
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 2.8
                            }
                        }
                    }

                    // Expanded user voices list
                    readonly property real listTop: importBox.visible
                        ? (importBox.y + importBox.height + 5)
                        : renameBar.visible
                            ? (renameBar.y + renameBar.height + 5)
                            : (quickRow.y + 28)

                    Flickable {
                        y: uvBody.listTop
                        width: parent.width
                        height: Math.max(24, parent.height - uvBody.listTop)
                        contentWidth: width
                        contentHeight: vCol.implicitHeight
                        clip: true

                        Column {
                            id: vCol
                            width: parent.width
                            spacing: 4

                            Text {
                                visible: drawer.customVoiceList.length === 0
                                text: drawer.t("voice.empty_custom", "Своих голосов пока нет")
                                color: drawer.theme.drawerFaint
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 1.8
                            }

                            Repeater {
                                model: drawer.customVoiceList
                                delegate: Item {
                                    id: uvRow
                                    required property var modelData
                                    readonly property string vSlug: String(modelData.name || modelData.slug || modelData.action || "")
                                    readonly property string vTitle: String(modelData.title || vSlug)
                                    readonly property bool isActive: Boolean(modelData.active)
                                        || (drawer.sc3.activeVoiceSlug !== undefined && drawer.sc3.activeVoiceSlug === vSlug)
                                    readonly property bool confirmingDelete: drawer.confirmDeleteSlug === vSlug
                                    width: vCol.width
                                    height: 24

                                    Rectangle {
                                        objectName: "userVoiceApply-" + uvRow.vSlug
                                        width: uvRow.confirmingDelete
                                            ? Math.max(60, parent.width - delConfirmRow.width - 4)
                                            : Math.max(60, parent.width - actionBtns.width - 4)
                                        height: parent.height
                                        radius: drawer.theme.uiRadius === 0 ? 0 : 4
                                        color: uvArea.containsMouse && drawer.isFull ? drawer.theme.menuHover : "transparent"
                                        border.width: uvRow.isActive ? 1 : 0
                                        border.color: drawer.theme.accent
                                        Text {
                                            x: 5
                                            width: parent.width - 10
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: "• " + uvRow.vTitle
                                            color: uvRow.isActive ? drawer.theme.accent : drawer.theme.drawerDim
                                            font.family: drawer.theme.fontUi
                                            font.pixelSize: drawer.ts - 1.5
                                            elide: Text.ElideRight
                                        }
                                        MouseArea {
                                            id: uvArea
                                            anchors.fill: parent
                                            enabled: drawer.isFull && uvRow.vSlug !== ""
                                            hoverEnabled: true
                                            cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                            onClicked: {
                                                if (drawer.sc3 && drawer.sc3.applyVoice)
                                                    drawer.sc3.applyVoice(uvRow.vSlug);
                                            }
                                        }
                                    }

                                    Row {
                                        id: actionBtns
                                        visible: !uvRow.confirmingDelete
                                        anchors.right: parent.right
                                        spacing: 3
                                        VBtn {
                                            objectName: "userVoiceDup-" + uvRow.vSlug
                                            implicitWidth: 24
                                            implicitHeight: 24
                                            enabledBtn: uvRow.vSlug !== ""
                                            text: "2×"
                                            Accessible.name: drawer.t("voice.duplicate", "Дублировать голос")
                                            onClicked: {
                                                if (drawer.sc3 && drawer.sc3.duplicateVoice) {
                                                    const copySlug = drawer.nextVoiceSlug(uvRow.vSlug);
                                                    drawer.sc3.duplicateVoice(uvRow.vSlug, copySlug, uvRow.vTitle + " (copy)");
                                                    drawer.showBanner(drawer.t("voice.cloned", "Голос продублирован"));
                                                }
                                            }
                                        }
                                        Rectangle {
                                            objectName: "userVoiceRename-" + uvRow.vSlug
                                            width: 24
                                            height: 24
                                            radius: drawer.theme.uiRadius === 0 ? 0 : 4
                                            opacity: uvRow.vSlug !== "" ? 1 : 0.4
                                            color: renArea.containsMouse ? drawer.theme.menuHover : drawer.theme.graphBg
                                            border.width: 1
                                            border.color: drawer.theme.drawerCardEdge
                                            Accessible.role: Accessible.Button
                                            Accessible.name: drawer.t("voice.rename", "Переименовать")
                                            Glyph {
                                                anchors.centerIn: parent
                                                size: 13
                                                stroke: 2
                                                color: drawer.theme.drawerText
                                                strokePath: Icons.pencil
                                            }
                                            MouseArea {
                                                id: renArea
                                                anchors.fill: parent
                                                enabled: uvRow.vSlug !== ""
                                                hoverEnabled: true
                                                cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                                onClicked: {
                                                    drawer.importOpen = false;
                                                    drawer.confirmDeleteSlug = "";
                                                    drawer.renameSlug = uvRow.vSlug;
                                                    drawer.renameTitleInput = uvRow.vTitle;
                                                }
                                            }
                                        }
                                        VBtn {
                                            objectName: "userVoiceExport-" + uvRow.vSlug
                                            implicitWidth: 38
                                            implicitHeight: 24
                                            enabledBtn: uvRow.vSlug !== ""
                                            text: "TOML"
                                            Accessible.name: drawer.t("common.export", "Экспорт")
                                            onClicked: {
                                                if (!drawer.sc3 || !drawer.sc3.exportVoiceToml) return;
                                                const txt = drawer.sc3.exportVoiceToml(uvRow.vSlug);
                                                if (txt && drawer.sc3.copyText) {
                                                    drawer.sc3.copyText(txt);
                                                    drawer.showBanner(drawer.t("voice.export_copied", "TOML голоса скопирован"));
                                                }
                                            }
                                        }
                                        VBtn {
                                            objectName: "userVoiceDelete-" + uvRow.vSlug
                                            implicitWidth: 22
                                            implicitHeight: 24
                                            danger: true
                                            enabledBtn: uvRow.vSlug !== ""
                                            text: "×"
                                            Accessible.name: drawer.t("common.delete", "Удалить")
                                            onClicked: {
                                                drawer.renameSlug = "";
                                                drawer.confirmDeleteSlug = uvRow.vSlug;
                                            }
                                        }
                                    }

                                    Row {
                                        id: delConfirmRow
                                        visible: uvRow.confirmingDelete
                                        anchors.right: parent.right
                                        spacing: 3
                                        VBtn {
                                            objectName: "userVoiceDeleteConfirm-" + uvRow.vSlug
                                            implicitHeight: 24
                                            danger: true
                                            text: drawer.t("voice.delete_confirm_q", "Удалить?")
                                            onClicked: {
                                                if (drawer.sc3 && drawer.sc3.deleteVoice)
                                                    drawer.sc3.deleteVoice(uvRow.vSlug);
                                                drawer.confirmDeleteSlug = "";
                                            }
                                        }
                                        VBtn {
                                            objectName: "userVoiceDeleteCancel-" + uvRow.vSlug
                                            implicitWidth: 22
                                            implicitHeight: 24
                                            text: "×"
                                            Accessible.name: drawer.t("common.cancel", "Отмена")
                                            onClicked: drawer.confirmDeleteSlug = ""
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        // Column 2: Interactive 2D Pitch × Formant pad
        Card {
            id: mapCard
            theme: drawer.theme
            width: mainRow.inner * 0.27
            height: mainRow.height
            title: drawer.t("voice.pitch", "Высота") + " × " + drawer.t("voice.formant", "Форманта")
            badge: (drawer.useClassicVc ? (drawer.fx && drawer.fx.vc && drawer.fx.vc.on ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл."))
                   : drawer.hasVcPro ? (drawer.fx.vcpro.on ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.")) : "")
            badgeOn: drawer.useClassicVc ? !!(drawer.fx && drawer.fx.vc && drawer.fx.vc.on) : !!(drawer.fx && drawer.fx.vcpro && drawer.fx.vcpro.on)
            badgeInteractive: drawer.isFull && (drawer.useClassicVc || drawer.hasVcPro)
            onBadgeClicked: {
                if (drawer.useClassicVc)
                    drawer.sendPatch([["vc.on", drawer.fx.vc.on ? "off" : "on"]]);
                else
                    drawer.sendPatch([["vcpro.on", drawer.fx.vcpro.on ? "off" : "on"]]);
            }

            Item {
                Row {
                    id: vcModeRow
                    visible: drawer.hasVc && drawer.hasVcPro
                    width: parent.width
                    spacing: 6
                    Repeater {
                        model: [
                            { classic: false, label: drawer.t("voice.vc_pro", "Pro (0x88)") },
                            { classic: true, label: drawer.t("voice.vc_classic", "Classic (0x87)") }
                        ]
                        delegate: Rectangle {
                            required property var modelData
                            objectName: modelData.classic ? "vcModeClassicBtn" : "vcModeProBtn"
                            width: (parent.width - 6) / 2
                            height: 22
                            radius: drawer.theme.uiRadius === 0 ? 0 : 4
                            color: drawer.vcClassicMode === modelData.classic ? Qt.alpha(drawer.theme.accent, 0.2) : drawer.theme.graphBg
                            border.width: 1
                            border.color: drawer.vcClassicMode === modelData.classic ? drawer.theme.accent : drawer.theme.drawerCardEdge
                            Text {
                                anchors.centerIn: parent
                                text: parent.modelData.label
                                color: drawer.vcClassicMode === parent.modelData.classic ? drawer.theme.accent : drawer.theme.drawerDim
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 2
                                font.bold: drawer.vcClassicMode === parent.modelData.classic
                            }
                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: drawer.vcClassicMode = parent.modelData.classic
                            }
                        }
                    }
                }
                Item {
                    id: pad
                    readonly property real padL: 24
                    readonly property real padB: 18
                    y: vcModeRow.visible ? 28 : 0
                    width: parent.width
                    height: parent.height - 38 - y
                    readonly property real pw: width - padL
                    readonly property real ph: height - padB
                    function px(pct) { return padL + pw * Math.max(0, Math.min(1, (pct - 50) / 150)); }
                    function py(pct) { return ph * (1 - Math.max(0, Math.min(1, (pct - 50) / 150))); }
                    function pitchAt(x) { return Math.round(50 + Math.max(0, Math.min(1, (x - padL) / Math.max(1, pw))) * 150); }
                    function formantAt(y) { return Math.round(50 + (1 - Math.max(0, Math.min(1, y / Math.max(1, ph)))) * 150); }

                    Rectangle {
                        x: pad.padL
                        width: pad.pw
                        height: pad.ph
                        radius: 3
                        color: drawer.theme.graphBg
                        border.width: 1
                        border.color: drawer.theme.graphGrid
                    }
                    Rectangle { x: pad.px(100); width: 1; height: pad.ph; color: drawer.theme.graphGridStrong }
                    Rectangle { x: pad.padL; y: pad.py(100); width: pad.pw; height: 1; color: drawer.theme.graphGridStrong }

                    Label { x: pad.padL; y: pad.ph + 3; text: "50%"; font.pixelSize: 11 }
                    Label { anchors.right: parent.right; y: pad.ph + 3; text: "200% → " + drawer.t("voice.pitch", "Высота"); font.pixelSize: 11 }
                    Label {
                        x: -pad.ph / 2 + 5
                        y: pad.ph / 2 - 6
                        rotation: -90
                        width: pad.ph
                        horizontalAlignment: Text.AlignHCenter
                        text: drawer.t("voice.formant", "Форманта")
                        font.pixelSize: 11
                    }

                    Repeater {
                        model: drawer.voiceData ? drawer.factory : []
                        delegate: Item {
                            required property var modelData
                            readonly property var info: drawer.dataOf(modelData.key)
                            visible: !!info
                            x: info ? pad.px(100 + info.pitch * 4) : 0
                            y: info ? pad.py(100 + info.formant * 4) : 0
                            Rectangle {
                                x: -3; y: -3; width: 6; height: 6; radius: 3
                                color: drawer.theme.drawerFaint
                            }
                            Text {
                                x: 5; y: -6
                                text: parent.modelData.name
                                color: drawer.theme.drawerFaint
                                font.family: drawer.theme.fontUi
                                font.pixelSize: 10
                            }
                        }
                    }

                    Rectangle {
                        x: pad.px(drawer.padPitch) - width / 2
                        y: pad.py(drawer.padFormant) - height / 2
                        width: drawer.padDragging ? 18 : 14
                        height: width
                        radius: width / 2
                        color: drawer.theme.accent
                        border.width: 2
                        border.color: drawer.theme.accentLight
                    }

                    MouseArea {
                        anchors.fill: parent
                        enabled: drawer.isFull && (drawer.hasVcPro || drawer.hasVc || drawer.hasPitch)
                        hoverEnabled: enabled
                        preventStealing: true
                        cursorShape: enabled ? Qt.CrossCursor : Qt.ArrowCursor
                        onPressed: mouse => {
                            drawer.padDragging = true;
                            drawer.dragPitch = pad.pitchAt(mouse.x);
                            drawer.dragFormant = pad.formantAt(mouse.y);
                        }
                        onPositionChanged: mouse => {
                            if (!pressed) return;
                            drawer.dragPitch = pad.pitchAt(mouse.x);
                            drawer.dragFormant = pad.formantAt(mouse.y);
                        }
                        onReleased: mouse => {
                            const p = pad.pitchAt(mouse.x);
                            const f = pad.formantAt(mouse.y);
                            drawer.padDragging = false;
                            if (drawer.useClassicVc) {
                                drawer.sendPatch([["vc.on", "on"], ["vc.pitch", p], ["vc.formant", f]]);
                            } else if (drawer.hasVcPro) {
                                drawer.sendPatch([["vcpro.on", "on"], ["vcpro.pitch", p], ["vcpro.formant", f]]);
                            } else if (drawer.hasPitch) {
                                const semi = Math.max(-12, Math.min(12, Math.round((p - 100) / 4 * 10) / 10));
                                drawer.sendPatch([["pitch.on", "on"], ["pitch.semitones", semi]]);
                            }
                        }
                    }
                }
                Row {
                    y: parent.height - 26
                    width: parent.width
                    spacing: 12
                    Text {
                        text: drawer.t("voice.pitch", "Pitch") + ": " + Math.round(drawer.padPitch) + "%"
                        color: drawer.theme.drawerText
                        font.family: drawer.theme.fontValue
                        font.pixelSize: drawer.ts - 1
                        font.bold: true
                    }
                    Text {
                        text: drawer.t("voice.formant", "Formant") + ": " + Math.round(drawer.padFormant) + "%"
                        color: drawer.theme.drawerText
                        font.family: drawer.theme.fontValue
                        font.pixelSize: drawer.ts - 1
                        font.bold: true
                    }
                }
            }
        }

        // Column 3: Tabbed FX Rack — "Spatial" (Echo / Reverb / Plate) | "Mod" (FreqShift / Howling / Pitch)
        Item {
            id: fxCol
            width: mainRow.inner * 0.39
            height: mainRow.height

            Row {
                width: parent.width
                height: 26
                spacing: 6
                Repeater {
                    model: [
                        { id: "spatial", label: drawer.t("voice.tab.spatial", "Пространство") },
                        { id: "mod", label: drawer.t("voice.tab.mod", "Модуляция") }
                    ]
                    delegate: Rectangle {
                        required property var modelData
                        readonly property bool sel: drawer.fxTab === modelData.id
                        objectName: "voiceFxTab-" + modelData.id
                        width: (parent.width - 6) / 2
                        height: 24
                        radius: drawer.theme.uiRadius === 0 ? 0 : 4
                        color: sel ? Qt.alpha(drawer.theme.accent, 0.16)
                             : fTabArea.containsMouse ? drawer.theme.menuHover : drawer.theme.graphBg
                        border.width: 1
                        border.color: sel ? drawer.theme.accent : drawer.theme.drawerCardEdge
                        Text {
                            anchors.centerIn: parent
                            text: parent.modelData.label
                            color: parent.sel ? drawer.theme.accent : drawer.theme.drawerText
                            font.family: drawer.theme.fontUi
                            font.pixelSize: drawer.ts - 1.5
                            font.bold: parent.sel
                        }
                        MouseArea {
                            id: fTabArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: drawer.fxTab = parent.modelData.id
                        }
                    }
                }
            }

            // ---- FX Tab: Spatial (Echo, Reverb, Plate)
            Column {
                visible: drawer.fxTab === "spatial"
                y: 32
                width: parent.width
                height: parent.height - 32
                spacing: 10

                Row {
                    width: parent.width
                    height: 204
                    spacing: 10
                    readonly property real cw: (width - spacing) / 2

                    // Echo (0x89)
                    Card {
                        theme: drawer.theme
                        width: parent.cw
                        height: parent.height
                        title: drawer.t("voice.echo", "Эхо") + " (0x89)"
                        ready: !!(drawer.fx && drawer.fx.echo)
                        badge: ready && drawer.fx.echo.on ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.")
                        badgeOn: !!(drawer.fx && drawer.fx.echo && drawer.fx.echo.on)
                        badgeInteractive: drawer.isFull && ready
                        onBadgeClicked: drawer.sendPatch([["echo.on", drawer.fx.echo.on ? "off" : "on"]])

                        Item {
                            Flickable {
                                anchors.fill: parent
                                contentWidth: width
                                contentHeight: echoCol.implicitHeight
                                clip: true
                                Column {
                                    id: echoCol
                                    width: parent.width
                                    spacing: 3
                                    readonly property var e: drawer.fx.echo
                                    ParamRow {
                                        theme: drawer.theme; width: parent.width
                                        label: drawer.t("voice.echo.delay", "Задержка")
                                        value: Math.round(parent.e.delay !== undefined ? parent.e.delay : 0) + " " + drawer.t("eq.unit.ms", "мс")
                                        valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.ms", "мс")
                                        interactive: drawer.isFull
                                        minVal: 0; maxVal: 500; step: 5
                                        rawValue: parent.e.delay !== undefined ? Number(parent.e.delay) : 0
                                        fraction: rawValue / 500
                                        onValueCommitted: v => drawer.sendPatch([["echo.delay", Math.round(v)]])
                                    }
                                    ParamRow {
                                        theme: drawer.theme; width: parent.width
                                        label: drawer.t("voice.echo.atten", "Затухание")
                                        value: String(Math.round(parent.e.atten !== undefined ? parent.e.atten : 0))
                                        valueFormatter: v => String(Math.round(v))
                                        interactive: drawer.isFull
                                        minVal: 0; maxVal: 32767; step: 256
                                        rawValue: parent.e.atten !== undefined ? Number(parent.e.atten) : 0
                                        fraction: rawValue / 32767
                                        onValueCommitted: v => drawer.sendPatch([["echo.atten", Math.round(v)]])
                                    }
                                    ParamRow {
                                        theme: drawer.theme; width: parent.width
                                        label: drawer.t("voice.echo.fc", "Срез ВЧ")
                                        value: Math.round(parent.e.fc !== undefined ? parent.e.fc : 0) + " " + drawer.t("eq.unit.hz", "Гц")
                                        valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.hz", "Гц")
                                        interactive: drawer.isFull
                                        minVal: 0; maxVal: 20000; step: 100
                                        rawValue: parent.e.fc !== undefined ? Number(parent.e.fc) : 2000
                                        fraction: rawValue / 20000
                                        onValueCommitted: v => drawer.sendPatch([["echo.fc", Math.round(v)]])
                                    }
                                    ParamRow {
                                        theme: drawer.theme; width: parent.width
                                        label: drawer.t("voice.echo.max_delay", "Макс. задержка")
                                        value: Math.round(parent.e.maxDelay !== undefined ? parent.e.maxDelay : 0) + " " + drawer.t("eq.unit.ms", "мс")
                                        valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.ms", "мс")
                                        interactive: drawer.isFull
                                        minVal: 0; maxVal: 500; step: 10
                                        rawValue: Math.min(500, parent.e.maxDelay !== undefined ? Number(parent.e.maxDelay) : 0)
                                        fraction: rawValue / 500
                                        onValueCommitted: v => drawer.sendPatch([["echo.max_delay", Math.round(Math.min(500, v))]])
                                    }
                                    Rectangle {
                                        objectName: "echoDirectToggle"
                                        width: parent.width
                                        height: 22
                                        radius: drawer.theme.uiRadius === 0 ? 0 : 4
                                        color: echoCol.e.direct ? Qt.alpha(drawer.theme.accent, 0.16) : drawer.theme.graphBg
                                        border.width: 1
                                        border.color: echoCol.e.direct ? Qt.alpha(drawer.theme.accent, 0.65) : drawer.theme.drawerCardEdge
                                        Text {
                                            anchors.centerIn: parent
                                            text: drawer.t("voice.echo.direct", "Прямой сигнал") + ": "
                                                  + (echoCol.e.direct ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл."))
                                            color: echoCol.e.direct ? drawer.theme.accent : drawer.theme.drawerDim
                                            font.family: drawer.theme.fontUi
                                            font.pixelSize: drawer.ts - 2
                                        }
                                        MouseArea {
                                            anchors.fill: parent
                                            enabled: drawer.isFull
                                            cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                            onClicked: drawer.sendPatch([["echo.direct", echoCol.e.direct ? "off" : "on"]])
                                        }
                                    }
                                }
                            }
                        }
                    }

                    // Reverb (0x8A)
                    Card {
                        theme: drawer.theme
                        width: parent.cw
                        height: parent.height
                        title: drawer.t("voice.card.reverb", "Реверб") + " (0x8A)"
                        ready: !!(drawer.fx && drawer.fx.reverb)
                        badge: ready && drawer.fx.reverb.on ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.")
                        badgeOn: !!(drawer.fx && drawer.fx.reverb && drawer.fx.reverb.on)
                        badgeInteractive: drawer.isFull && ready
                        onBadgeClicked: drawer.sendPatch([["reverb.on", drawer.fx.reverb.on ? "off" : "on"]])

                        Item {
                            Flickable {
                                anchors.fill: parent
                                contentWidth: width
                                contentHeight: revCol.implicitHeight
                                clip: true
                                Column {
                                    id: revCol
                                    width: parent.width
                                    spacing: 3
                                    readonly property var r: drawer.fx.reverb
                                    ParamRow {
                                        theme: drawer.theme; width: parent.width
                                        label: drawer.t("voice.reverb.dry", "Сухой")
                                        value: Math.round(parent.r.dry !== undefined ? parent.r.dry : 0) + "%"
                                        valueFormatter: v => Math.round(v) + "%"
                                        interactive: drawer.isFull
                                        minVal: 0; maxVal: 200; step: 2
                                        rawValue: parent.r.dry !== undefined ? Number(parent.r.dry) : 0
                                        fraction: rawValue / 200
                                        onValueCommitted: v => drawer.sendPatch([["reverb.dry", Math.round(v)]])
                                    }
                                    ParamRow {
                                        theme: drawer.theme; width: parent.width
                                        label: drawer.t("voice.reverb.wet", "Обработанный")
                                        value: Math.round(parent.r.wet !== undefined ? parent.r.wet : 0) + "%"
                                        valueFormatter: v => Math.round(v) + "%"
                                        interactive: drawer.isFull
                                        minVal: 0; maxVal: 200; step: 2
                                        rawValue: parent.r.wet !== undefined ? Number(parent.r.wet) : 0
                                        fraction: rawValue / 200
                                        onValueCommitted: v => drawer.sendPatch([["reverb.wet", Math.round(v)]])
                                    }
                                    ParamRow {
                                        theme: drawer.theme; width: parent.width
                                        label: drawer.t("voice.reverb.room", "Комната")
                                        value: Math.round(parent.r.room !== undefined ? parent.r.room : 0) + "%"
                                        valueFormatter: v => Math.round(v) + "%"
                                        interactive: drawer.isFull
                                        minVal: 0; maxVal: 100; step: 1
                                        rawValue: parent.r.room !== undefined ? Number(parent.r.room) : 0
                                        fraction: rawValue / 100
                                        onValueCommitted: v => drawer.sendPatch([["reverb.room", Math.round(v)]])
                                    }
                                    ParamRow {
                                        theme: drawer.theme; width: parent.width
                                        label: drawer.t("voice.reverb.damp", "Демпфирование")
                                        value: Math.round(parent.r.damp !== undefined ? parent.r.damp : 0) + "%"
                                        valueFormatter: v => Math.round(v) + "%"
                                        interactive: drawer.isFull
                                        minVal: 0; maxVal: 100; step: 1
                                        rawValue: parent.r.damp !== undefined ? Number(parent.r.damp) : 0
                                        fraction: rawValue / 100
                                        onValueCommitted: v => drawer.sendPatch([["reverb.damp", Math.round(v)]])
                                    }
                                    ParamRow {
                                        theme: drawer.theme; width: parent.width
                                        label: drawer.t("voice.reverb.width", "Ширина")
                                        value: Math.round(parent.r.width !== undefined ? parent.r.width : 0) + "%"
                                        valueFormatter: v => Math.round(v) + "%"
                                        interactive: drawer.isFull
                                        minVal: 0; maxVal: 100; step: 1
                                        rawValue: parent.r.width !== undefined ? Number(parent.r.width) : 0
                                        fraction: rawValue / 100
                                        onValueCommitted: v => drawer.sendPatch([["reverb.width", Math.round(v)]])
                                    }
                                    Rectangle {
                                        objectName: "reverbMonoToggle"
                                        width: parent.width
                                        height: 22
                                        radius: drawer.theme.uiRadius === 0 ? 0 : 4
                                        color: revCol.r.mono ? Qt.alpha(drawer.theme.accent, 0.16) : drawer.theme.graphBg
                                        border.width: 1
                                        border.color: revCol.r.mono ? Qt.alpha(drawer.theme.accent, 0.65) : drawer.theme.drawerCardEdge
                                        Text {
                                            anchors.centerIn: parent
                                            text: drawer.t("voice.reverb.mono", "Моно") + ": "
                                                  + (revCol.r.mono ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл."))
                                            color: revCol.r.mono ? drawer.theme.accent : drawer.theme.drawerDim
                                            font.family: drawer.theme.fontUi
                                            font.pixelSize: drawer.ts - 2
                                        }
                                        MouseArea {
                                            anchors.fill: parent
                                            enabled: drawer.isFull
                                            cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                            onClicked: drawer.sendPatch([["reverb.mono", revCol.r.mono ? "off" : "on"]])
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                // Plate Reverb (0x8B) — full width 2-column grid for all 7 controls
                Card {
                    theme: drawer.theme
                    width: parent.width
                    height: parent.height - 214
                    title: drawer.t("voice.card.plate", "Пластина") + " (0x8B)"
                    ready: !!(drawer.fx && drawer.fx.plate)
                    badge: ready && drawer.fx.plate.on ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.")
                    badgeOn: !!(drawer.fx && drawer.fx.plate && drawer.fx.plate.on)
                    badgeInteractive: drawer.isFull && ready
                    pendingNote: ""
                    onBadgeClicked: drawer.sendPatch([["plate.on", drawer.fx.plate.on ? "off" : "on"]])

                    Item {
                        Flickable {
                            anchors.fill: parent
                            contentWidth: width
                            contentHeight: plateGrid.implicitHeight
                            clip: true
                            Grid {
                                id: plateGrid
                                width: parent.width
                                columns: 2
                                columnSpacing: 12
                                rowSpacing: 1
                                readonly property real cw: (width - columnSpacing) / 2
                                readonly property var p: drawer.fx.plate
                                ParamRow {
                                    theme: drawer.theme; width: plateGrid.cw
                                    label: drawer.t("voice.plate.wet", "Баланс")
                                    value: Math.round(plateGrid.p.wet !== undefined ? plateGrid.p.wet : 0) + "%"
                                    valueFormatter: v => Math.round(v) + "%"
                                    interactive: drawer.isFull
                                    minVal: 0; maxVal: 200; step: 2
                                    rawValue: plateGrid.p.wet !== undefined ? Number(plateGrid.p.wet) : 0
                                    fraction: rawValue / 200
                                    onValueCommitted: v => drawer.sendPatch([["plate.wet", Math.round(v)]])
                                }
                                ParamRow {
                                    objectName: "platePredelayRow"
                                    theme: drawer.theme; width: plateGrid.cw
                                    label: drawer.t("voice.plate.predelay", "Предзадержка")
                                    value: Math.round(plateGrid.p.predelay !== undefined ? plateGrid.p.predelay : 0) + " " + drawer.t("eq.unit.ms", "мс")
                                    valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.ms", "мс")
                                    interactive: drawer.isFull
                                    minVal: 0; maxVal: 200; step: 1
                                    rawValue: plateGrid.p.predelay !== undefined ? Number(plateGrid.p.predelay) : 0
                                    fraction: rawValue / 200
                                    onValueCommitted: v => drawer.sendPatch([["plate.predelay", Math.round(v)]])
                                }
                                ParamRow {
                                    theme: drawer.theme; width: plateGrid.cw
                                    label: drawer.t("voice.plate.decay", "Затухание")
                                    value: Math.round(plateGrid.p.decay !== undefined ? plateGrid.p.decay : 0) + "%"
                                    valueFormatter: v => Math.round(v) + "%"
                                    interactive: drawer.isFull
                                    minVal: 0; maxVal: 100; step: 1
                                    rawValue: plateGrid.p.decay !== undefined ? Number(plateGrid.p.decay) : 0
                                    fraction: rawValue / 100
                                    onValueCommitted: v => drawer.sendPatch([["plate.decay", Math.round(v)]])
                                }
                                ParamRow {
                                    theme: drawer.theme; width: plateGrid.cw
                                    label: drawer.t("voice.plate.damp", "Демпфирование")
                                    value: Math.round(plateGrid.p.damp !== undefined ? plateGrid.p.damp : 0) + "%"
                                    valueFormatter: v => Math.round(v) + "%"
                                    interactive: drawer.isFull
                                    minVal: 0; maxVal: 100; step: 1
                                    rawValue: plateGrid.p.damp !== undefined ? Number(plateGrid.p.damp) : 0
                                    fraction: rawValue / 100
                                    onValueCommitted: v => drawer.sendPatch([["plate.damp", Math.round(v)]])
                                }
                                ParamRow {
                                    theme: drawer.theme; width: plateGrid.cw
                                    label: drawer.t("voice.plate.highcut", "Срез ВЧ")
                                    value: Math.round(plateGrid.p.highcut !== undefined ? plateGrid.p.highcut : 0) + " " + drawer.t("eq.unit.hz", "Гц")
                                    valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.hz", "Гц")
                                    interactive: drawer.isFull
                                    minVal: 0; maxVal: 20000; step: 100
                                    rawValue: plateGrid.p.highcut !== undefined ? Number(plateGrid.p.highcut) : 0
                                    fraction: rawValue / 20000
                                    onValueCommitted: v => drawer.sendPatch([["plate.highcut", Math.round(v)]])
                                }
                                ParamRow {
                                    theme: drawer.theme; width: plateGrid.cw
                                    label: drawer.t("voice.plate.diffusion", "Диффузия")
                                    value: Math.round(plateGrid.p.diffusion !== undefined ? plateGrid.p.diffusion : 0) + "%"
                                    valueFormatter: v => Math.round(v) + "%"
                                    interactive: drawer.isFull
                                    minVal: 0; maxVal: 100; step: 1
                                    rawValue: plateGrid.p.diffusion !== undefined ? Number(plateGrid.p.diffusion) : 0
                                    fraction: rawValue / 100
                                    onValueCommitted: v => drawer.sendPatch([["plate.diffusion", Math.round(v)]])
                                }
                                ParamRow {
                                    objectName: "plateModRow"
                                    theme: drawer.theme; width: plateGrid.cw
                                    label: drawer.t("voice.plate.mod", "Модуляция")
                                    value: Math.round(plateGrid.p.mod !== undefined ? plateGrid.p.mod : 0) + "%"
                                    valueFormatter: v => Math.round(v) + "%"
                                    interactive: drawer.isFull
                                    minVal: 0; maxVal: 100; step: 1
                                    rawValue: plateGrid.p.mod !== undefined ? Number(plateGrid.p.mod) : 0
                                    fraction: rawValue / 100
                                    onValueCommitted: v => drawer.sendPatch([["plate.mod", Math.round(v)]])
                                }
                            }
                        }
                    }
                }
            }

            // ---- FX Tab: Mod (FreqShift, Howling, Pitch)
            Column {
                visible: drawer.fxTab === "mod"
                y: 32
                width: parent.width
                height: parent.height - 32
                spacing: 12

                Card {
                    theme: drawer.theme
                    width: parent.width
                    height: 112
                    title: drawer.t("voice.card.freqshift", "Сдвиг Гц") + " (0x83)"
                    ready: !!(drawer.fx && drawer.fx.freqshift)
                    badge: ready && drawer.fx.freqshift.on ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.")
                    badgeOn: !!(drawer.fx && drawer.fx.freqshift && drawer.fx.freqshift.on)
                    badgeInteractive: drawer.isFull && ready
                    pendingNote: ""
                    onBadgeClicked: drawer.sendPatch([["freqshift.on", drawer.fx.freqshift.on ? "off" : "on"]])

                    Item {
                        ParamRow {
                            theme: drawer.theme
                            width: parent.width
                            label: drawer.t("voice.freqshift.delta", "Сдвиг, Гц")
                            value: Math.round(drawer.fx.freqshift.delta !== undefined ? drawer.fx.freqshift.delta : 0) + " " + drawer.t("eq.unit.hz", "Гц")
                            valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.hz", "Гц")
                            interactive: drawer.isFull
                            minVal: -100; maxVal: 100; step: 1
                            dblClickValue: 0
                            rawValue: drawer.fx.freqshift.delta !== undefined ? Number(drawer.fx.freqshift.delta) : 0
                            fraction: (rawValue + 100) / 200
                            centre: 0.5
                            onValueCommitted: v => drawer.sendPatch([["freqshift.delta", Math.round(v)]])
                        }
                    }
                }

                Card {
                    theme: drawer.theme
                    width: parent.width
                    height: 112
                    title: drawer.t("voice.card.howling", "Антизавязка") + " (0x84)"
                    ready: !!(drawer.fx && drawer.fx.howling)
                    badge: ready && drawer.fx.howling.on ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.")
                    badgeOn: !!(drawer.fx && drawer.fx.howling && drawer.fx.howling.on)
                    badgeInteractive: drawer.isFull && ready
                    pendingNote: ""
                    onBadgeClicked: drawer.sendPatch([["howling.on", drawer.fx.howling.on ? "off" : "on"]])

                    Item {
                        Column {
                            width: parent.width
                            spacing: 6
                            Text {
                                text: drawer.t("voice.howling.mode", "Режим")
                                color: drawer.theme.drawerDim
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 1.5
                            }
                            Row {
                                width: parent.width
                                spacing: 6
                                Repeater {
                                    model: [0, 1, 2]
                                    delegate: VBtn {
                                        required property int modelData
                                        objectName: "howlingModeBtn-" + modelData
                                        width: (parent.width - 12) / 3
                                        implicitHeight: 26
                                        enabledBtn: drawer.isFull
                                        activeBtn: (drawer.fx.howling.mode !== undefined ? Number(drawer.fx.howling.mode) : 0) === modelData
                                        text: drawer.t("voice.howling.mode." + modelData, String(modelData))
                                        onClicked: drawer.sendPatch([["howling.mode", modelData]])
                                    }
                                }
                            }
                        }
                    }
                }

                Card {
                    theme: drawer.theme
                    width: parent.width
                    height: 112
                    title: drawer.t("voice.card.pitch", "Высота") + " (0x85)"
                    ready: !!(drawer.fx && drawer.fx.pitch)
                    badge: ready && drawer.fx.pitch.on ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.")
                    badgeOn: !!(drawer.fx && drawer.fx.pitch && drawer.fx.pitch.on)
                    badgeInteractive: drawer.isFull && ready
                    pendingNote: ""
                    onBadgeClicked: drawer.sendPatch([["pitch.on", drawer.fx.pitch.on ? "off" : "on"]])

                    Item {
                        ParamRow {
                            objectName: "pitchSemitonesRow"
                            theme: drawer.theme
                            width: parent.width
                            label: drawer.t("voice.pitch.semitones", "Полутоны")
                            value: drawer.st(drawer.fx.pitch.semitones !== undefined ? drawer.fx.pitch.semitones : 0)
                            valueFormatter: v => drawer.st(v)
                            interactive: drawer.isFull
                            minVal: -12; maxVal: 12; step: 0.5
                            dblClickValue: 0
                            rawValue: drawer.fx.pitch.semitones !== undefined ? Number(drawer.fx.pitch.semitones) : 0
                            fraction: Math.max(0, Math.min(1, (rawValue + 12) / 24))
                            centre: 0.5
                            onValueCommitted: v => drawer.sendPatch([["pitch.semitones", Math.round(v * 2) / 2]])
                        }
                    }
                }
            }
        }
    }
}
