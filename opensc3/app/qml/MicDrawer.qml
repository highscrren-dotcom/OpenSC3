import QtQuick

// MIC drawer: three sub-tabs:
//   "pc"  — voice EQ (0xA2 via EqEditor), gate (0x82), compressor note, MIC trim (0xAC);
//   "mon" — monitor EQ (0xA5), monitor DRC (0x9E via DrcCard), post/rec EQ (0xA6);
//   "hw"  — strictly read-only PGA1 (0x06), ADC1 (0x07), AGC1 (0x08) diagnostics.
Drawer {
    id: drawer
    required property QtObject sc3
    property string activeTab: "pc"    // "pc" | "mon" | "hw"
    property var pendingChanges: ({})  // staged changes when apply_mode === "manual_batch"

    Component.onDestruction: {
        if (drawer.sc3 && drawer.sc3.rtaEnabled && drawer.sc3.setRtaEnabled)
            drawer.sc3.setRtaEnabled(false);
        if (drawer.sc3 && drawer.sc3.voiceCheckState !== "idle" && drawer.sc3.stopVoiceCheck)
            drawer.sc3.stopVoiceCheck();
    }

    function t(k, fallback) {
        void(drawer.sc3.lang);
        const s = drawer.sc3 && drawer.sc3.tr ? drawer.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }
    readonly property bool isEn: drawer.sc3 && drawer.sc3.lang === "en"

    readonly property var dsp: sc3.dsp || ({})
    readonly property var eqData: dsp.eq && dsp.eq.slots ? dsp.eq : null
    readonly property var gateData: dsp.gate && dsp.gate.rows ? dsp.gate : null
    readonly property var compData: dsp.comp && dsp.comp.reduction ? dsp.comp : null
    readonly property var gainData: dsp.gain && dsp.gain.value !== undefined ? dsp.gain : null
    readonly property var monEqData: dsp.monEq && dsp.monEq.slots ? dsp.monEq : null
    readonly property var recEqData: dsp.recEq && dsp.recEq.slots ? dsp.recEq : null
    readonly property var drcMonData: dsp.drcMon && dsp.drcMon.threshold !== undefined ? dsp.drcMon : null
    readonly property var hwData: dsp.hwInput || null

    readonly property bool isManualBatch: {
        const cfg = sc3.config;
        return !!(cfg && cfg.safety && cfg.safety.apply_mode === "manual_batch");
    }
    readonly property bool canWriteSafe: sc3.connected && !sc3.frozen && sc3.writeTier !== "off"
    readonly property bool canWriteFull: sc3.connected && !sc3.frozen && sc3.writeTier === "dsp_full"
    readonly property int pendingCount: Object.keys(pendingChanges).length

    title: t("mic.title", "MIC")
    subtitle: t("mic.subtitle", "Обработка голоса")
    collapseText: t("common.collapse", "Свернуть")
    note: !sc3.connected ? t("link.disconnected", "отключён")
        : sc3.frozen ? t("header.frozen", "Запись в SC3 заблокирована")
        : sc3.writeTier === "off" ? t("profile.write_off_hint", "Запись в SC3 выключена — включите в настройках")
        : t("mic.note", "Изменения применяются вне эфира со сверкой чтением назад")
    bodyHeight: 416

    onActiveTabChanged: {
        if (activeTab === "mon" && (!monEqData || !drcMonData || !recEqData)) {
            if (sc3 && sc3.requestSectionNodes) sc3.requestSectionNodes("mic");
        } else if (activeTab === "hw" && !hwData) {
            if (sc3 && sc3.requestSectionNodes) sc3.requestSectionNodes("mic");
        }
    }

    function fmtNum(v, digits) {
        const s = Number(v || 0).toFixed(digits);
        return isEn ? s : s.replace(".", ",");
    }
    function dB(v) {
        const num = Number(v || 0);
        const sign = num > 0.05 ? "+" : num < -0.05 ? "−" : "";
        return sign + fmtNum(Math.abs(num), 1) + " " + t("eq.unit.db", isEn ? "dB" : "дБ");
    }
    function liveInDb(lvl) {
        const x = Number(lvl || 0);
        if (!isFinite(x) || x <= 0.001) return -80;
        return Math.max(-54, Math.min(0, -54 + 54 * x));
    }
    function liveInFrac(lvl) {
        const db = liveInDb(lvl);
        return Math.max(0, Math.min(1, (db + 80) / 80));
    }
    function liveInText(lvl) {
        const x = Number(lvl || 0);
        if (!isFinite(x) || x <= 0.001) return t("drc.neg_inf", "−∞");
        return Math.round(liveInDb(lvl)) + " " + t("eq.unit.db", isEn ? "dB" : "дБ");
    }
    function commitParams(changes) {
        if (!changes || changes.length === 0) return;
        if (isManualBatch) {
            const copy = Object.assign({}, pendingChanges);
            for (const pair of changes) copy[pair[0]] = pair[1];
            pendingChanges = copy;
        } else if (sc3 && sc3.patchParams) {
            sc3.patchParams(changes);
        }
    }
    function clearAllEqDrafts() {
        eqEditor.clearDraft();
        monEqEditor.clearDraft();
        recEqEditor.clearDraft();
    }
    function flushPending() {
        const keys = Object.keys(pendingChanges);
        if (keys.length === 0) return;
        const list = [];
        for (const k of keys) list.push([k, pendingChanges[k]]);
        pendingChanges = ({});
        clearAllEqDrafts();
        if (sc3 && sc3.patchParams) sc3.patchParams(list);
    }
    function resetPending() {
        pendingChanges = ({});
        clearAllEqDrafts();
    }

    component SmallBtn: Rectangle {
        property string text: ""
        property bool enabledBtn: true
        property bool activeBtn: false
        property bool danger: false
        signal clicked()
        implicitWidth: btnTxt.implicitWidth + 14
        implicitHeight: 24
        radius: drawer.theme.uiRadius === 0 ? 0 : 4
        opacity: enabledBtn ? 1 : 0.4
        color: activeBtn ? Qt.alpha(drawer.theme.accent, 0.2)
             : danger && btnArea.containsMouse && enabledBtn ? Qt.alpha(drawer.theme.warn, 0.2)
             : btnArea.containsMouse && enabledBtn ? drawer.theme.menuHover : drawer.theme.graphBg
        border.width: 1
        border.color: activeBtn ? drawer.theme.accent
                    : danger ? Qt.alpha(drawer.theme.warn, 0.65)
                    : drawer.theme.drawerCardEdge
        Text {
            id: btnTxt
            anchors.centerIn: parent
            text: parent.text
            color: parent.activeBtn ? drawer.theme.accent
                 : parent.danger ? drawer.theme.warn : drawer.theme.drawerText
            font.family: drawer.theme.fontUi
            font.pixelSize: drawer.ts - 1.5
            font.bold: parent.activeBtn
        }
        MouseArea {
            id: btnArea
            anchors.fill: parent
            enabled: parent.enabledBtn
            hoverEnabled: true
            cursorShape: parent.enabledBtn ? Qt.PointingHandCursor : Qt.ArrowCursor
            onClicked: parent.clicked()
        }
    }

    // ---- top sub-tab bar + RTA / Voice Check / manual batch actions
    Item {
        width: drawer.innerWidth
        height: 28

        Row {
            id: tabRow
            spacing: 6
            Repeater {
                model: [
                    { id: "pc", label: drawer.t("mic.tab.pc", "Обработка (ПК)") },
                    { id: "mon", label: drawer.t("mic.tab.monitor", "Монитор") },
                    { id: "hw", label: drawer.t("mic.tab.hw_input", "Вход (железо)") }
                ]
                delegate: Rectangle {
                    required property var modelData
                    readonly property bool sel: drawer.activeTab === modelData.id
                    objectName: "micTab-" + modelData.id
                    width: tabTxt.implicitWidth + 24
                    height: 26
                    radius: drawer.theme.uiRadius === 0 ? 0 : 5
                    color: sel ? Qt.alpha(drawer.theme.accent, 0.16)
                         : tabArea.containsMouse ? drawer.theme.menuHover : drawer.theme.graphBg
                    border.width: 1
                    border.color: sel ? drawer.theme.accent : drawer.theme.drawerCardEdge
                    Text {
                        id: tabTxt
                        anchors.centerIn: parent
                        text: parent.modelData.label
                        color: parent.sel ? drawer.theme.accent : drawer.theme.drawerText
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 0.5
                        font.bold: parent.sel
                    }
                    MouseArea {
                        id: tabArea
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: drawer.activeTab = parent.modelData.id
                    }
                }
            }
        }

        Row {
            id: rightActionRow
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            Rectangle {
                visible: drawer.activeTab === "mon"
                height: 22
                width: monBadge.implicitWidth + 16
                radius: 11
                color: Qt.alpha(drawer.theme.accent, 0.14)
                border.width: 1
                border.color: Qt.alpha(drawer.theme.accent, 0.55)
                Text {
                    id: monBadge
                    anchors.centerIn: parent
                    text: drawer.t("mic.head_only_badge", "Только наушники")
                    color: drawer.theme.accent
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                    font.bold: true
                }
            }
            Rectangle {
                visible: drawer.activeTab === "hw"
                height: 22
                width: hwBadge.implicitWidth + 16
                radius: 11
                color: drawer.theme.graphBg
                border.width: 1
                border.color: drawer.theme.drawerCardEdge
                Text {
                    id: hwBadge
                    anchors.centerIn: parent
                    text: drawer.t("common.readonly", "только просмотр")
                    color: drawer.theme.drawerDim
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                }
            }
            Text {
                objectName: "voiceCheckNoteText"
                visible: drawer.activeTab === "pc" && Boolean(drawer.sc3.voiceCheckNote)
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, Math.max(80, drawer.innerWidth - tabRow.width - 330))
                elide: Text.ElideRight
                text: String(drawer.sc3.voiceCheckNote || "")
                color: drawer.theme.warn
                font.family: drawer.theme.fontUi
                font.pixelSize: drawer.ts - 2
            }
            SmallBtn {
                objectName: "rtaToggleBtn"
                visible: drawer.activeTab === "pc"
                activeBtn: Boolean(drawer.sc3.rtaEnabled)
                enabledBtn: Boolean(drawer.sc3.audioPresent)
                text: drawer.t("eq.rta", "RTA")
                onClicked: {
                    if (drawer.sc3 && drawer.sc3.setRtaEnabled)
                        drawer.sc3.setRtaEnabled(!drawer.sc3.rtaEnabled);
                }
            }
            SmallBtn {
                objectName: "voiceCheckRecBtn"
                visible: drawer.activeTab === "pc"
                readonly property string vcState: String(drawer.sc3.voiceCheckState || "idle")
                activeBtn: vcState === "recording"
                danger: vcState === "recording"
                enabledBtn: vcState === "recording"
                    || (vcState === "idle" && Boolean(drawer.sc3.audioPresent) && drawer.sc3.live !== "on")
                text: vcState === "recording"
                    ? drawer.t("mic.voice_check.stop", "Стоп") + " " + Math.round((drawer.sc3.voiceCheckProgress || 0) * 100) + "%"
                    : drawer.t("mic.voice_check.record", "Тест 5 с")
                onClicked: {
                    if (!drawer.sc3) return;
                    if (vcState === "recording" && drawer.sc3.stopVoiceCheck)
                        drawer.sc3.stopVoiceCheck();
                    else if (drawer.sc3.startVoiceCheck)
                        drawer.sc3.startVoiceCheck();
                }
            }
            SmallBtn {
                objectName: "voiceCheckPlayBtn"
                visible: drawer.activeTab === "pc" && (Boolean(drawer.sc3.voiceCheckHasClip) || drawer.sc3.voiceCheckState === "playing")
                readonly property string vcState: String(drawer.sc3.voiceCheckState || "idle")
                activeBtn: vcState === "playing"
                enabledBtn: vcState === "playing"
                    || (vcState === "idle" && Boolean(drawer.sc3.voiceCheckHasClip) && drawer.sc3.live !== "on")
                text: vcState === "playing"
                    ? drawer.t("mic.voice_check.stop", "Стоп")
                    : drawer.t("mic.voice_check.play", "Повтор")
                onClicked: {
                    if (!drawer.sc3) return;
                    if (vcState === "playing" && drawer.sc3.stopVoiceCheck)
                        drawer.sc3.stopVoiceCheck();
                    else if (drawer.sc3.playVoiceCheck)
                        drawer.sc3.playVoiceCheck();
                }
            }
            SmallBtn {
                visible: drawer.isManualBatch && drawer.pendingCount > 0
                activeBtn: true
                text: drawer.t("common.apply", "Применить") + " (" + drawer.pendingCount + ")"
                onClicked: drawer.flushPending()
            }
            SmallBtn {
                visible: drawer.isManualBatch && drawer.pendingCount > 0
                text: drawer.t("common.reset", "Сбросить")
                onClicked: drawer.resetPending()
            }
        }
    }

    // =========================================================================
    // TAB: "pc"
    // =========================================================================
    Row {
        id: pcCards
        visible: drawer.activeTab === "pc"
        y: 36
        height: drawer.bodyHeight - 36
        spacing: 14
        readonly property real inner: drawer.innerWidth - 3 * spacing

        // Voice EQ (0xA2) via reusable EqEditor
        EqEditor {
            id: eqEditor
            theme: drawer.theme
            sc3: drawer.sc3
            prefix: "eq"
            graphObjectName: "micEqGraph"
            pregainObjectName: "eqPregainRow"
            width: pcCards.inner * 0.48
            height: pcCards.height
            title: drawer.t("eq.title", "Эквалайзер голоса")
            eqData: drawer.eqData
            editable: drawer.canWriteSafe
            tierRequired: "dsp_safe"
            rtaBins: drawer.sc3.rtaEnabled ? (drawer.sc3.rtaBins || []) : []
            useExternalCommit: true
            manualBatch: drawer.isManualBatch
            onParamsRequested: changes => drawer.commitParams(changes)
        }

        // Gate (0x82) with live sc3.levelIn input bar
        Card {
            id: gateCard
            theme: drawer.theme
            width: pcCards.inner * 0.19
            height: pcCards.height
            title: drawer.t("gate.title_short", drawer.isEn ? "Noise gate" : "Гейт")
            ready: drawer.gateData !== null
            badge: ready && drawer.gateData.on === false ? drawer.t("gate.off", "выкл") : drawer.t("gate.on", "вкл")
            badgeOn: drawer.gateData ? drawer.gateData.on !== false : false
            badgeInteractive: drawer.canWriteSafe && ready
            onBadgeClicked: {
                if (!drawer.canWriteSafe || !drawer.gateData) return;
                drawer.commitParams([["gate.on", drawer.gateData.on === false ? "on" : "off"]]);
            }

            Item {
                Item {
                    readonly property bool hasMockLevel: !!drawer.gateData.level
                    readonly property real shownFrac: hasMockLevel
                        ? drawer.gateData.level.fraction
                        : drawer.liveInFrac(drawer.sc3.levelIn)
                    readonly property string shownText: hasMockLevel
                        ? drawer.gateData.level.value
                        : drawer.liveInText(drawer.sc3.levelIn)
                    width: parent.width
                    height: 38
                    Text {
                        text: drawer.t("gate.level", "Вход")
                        color: drawer.theme.drawerDim
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 0.5
                    }
                    Text {
                        objectName: "gateLiveLevelText"
                        anchors.right: parent.right
                        text: parent.shownText
                        color: drawer.theme.drawerText
                        font.family: drawer.theme.fontValue
                        font.pixelSize: drawer.ts
                        font.bold: true
                        font.features: { "tnum": 1 }
                    }
                    Rectangle {
                        id: gateTrack
                        y: 22
                        width: parent.width
                        height: 8
                        radius: drawer.theme.uiRadius === 0 ? 0 : 2
                        color: drawer.theme.barTrack
                    }
                    Rectangle {
                        objectName: "gateLiveLevelBar"
                        y: gateTrack.y
                        width: gateTrack.width * Math.max(0, Math.min(1, parent.shownFrac))
                        height: gateTrack.height
                        radius: gateTrack.radius
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop { position: 0.0; color: Qt.alpha(drawer.theme.accent, 0.25) }
                            GradientStop { position: 1.0; color: drawer.theme.accent }
                        }
                    }
                    Rectangle {
                        visible: drawer.gateData.threshold !== undefined
                        x: gateTrack.width * (drawer.gateData.threshold || 0) - 1
                        y: gateTrack.y - 3
                        width: 2
                        height: gateTrack.height + 6
                        color: drawer.theme.drawerText
                    }
                }
                Column {
                    visible: !!drawer.gateData.raw
                    y: 48
                    width: parent.width
                    spacing: 8
                    readonly property var r: drawer.gateData.raw || ({})
                    ParamRow {
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.threshold", "Порог")
                        value: drawer.dB(parent.r.thresholdDb !== undefined ? parent.r.thresholdDb : -45)
                        valueFormatter: v => drawer.dB(v)
                        interactive: drawer.canWriteSafe
                        minVal: -80; maxVal: -20; step: 1
                        rawValue: parent.r.thresholdDb !== undefined ? parent.r.thresholdDb : -45
                        fraction: (rawValue + 80) / 60
                        onValueCommitted: v => drawer.commitParams([["gate.threshold", Math.round(v)]])
                    }
                    ParamRow {
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.ratio", "Степень")
                        value: "1:" + Math.round(parent.r.ratio !== undefined ? parent.r.ratio : 2)
                        valueFormatter: v => "1:" + Math.round(v)
                        interactive: drawer.canWriteSafe
                        minVal: 1; maxVal: 10; step: 1
                        rawValue: parent.r.ratio !== undefined ? parent.r.ratio : 2
                        fraction: (rawValue - 1) / 9
                        onValueCommitted: v => drawer.commitParams([["gate.ratio", Math.round(v)]])
                    }
                    ParamRow {
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.attack", "Атака")
                        value: Math.round(parent.r.attackMs !== undefined ? parent.r.attackMs : 3) + " " + drawer.t("eq.unit.ms", "мс")
                        valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.ms", "мс")
                        interactive: drawer.canWriteSafe
                        minVal: 1; maxVal: 100; step: 1
                        rawValue: parent.r.attackMs !== undefined ? parent.r.attackMs : 3
                        fraction: (rawValue - 1) / 99
                        onValueCommitted: v => drawer.commitParams([["gate.attack", Math.round(v)]])
                    }
                    ParamRow {
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.release", "Спад")
                        value: Math.round(parent.r.releaseMs !== undefined ? parent.r.releaseMs : 120) + " " + drawer.t("eq.unit.ms", "мс")
                        valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.ms", "мс")
                        interactive: drawer.canWriteSafe
                        minVal: 10; maxVal: 2000; step: 10
                        rawValue: parent.r.releaseMs !== undefined ? parent.r.releaseMs : 120
                        fraction: (rawValue - 10) / 1990
                        onValueCommitted: v => drawer.commitParams([["gate.release", Math.round(v)]])
                    }
                }
                // Fallback read-only rows for DemoState mock-up
                Column {
                    visible: !drawer.gateData.raw
                    y: 48
                    width: parent.width
                    spacing: 6
                    Repeater {
                        model: drawer.gateData.rows || []
                        delegate: ParamRow {
                            required property var modelData
                            theme: drawer.theme
                            width: parent.width
                            row: modelData
                        }
                    }
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.t("gate.release_note", "Смена спада вызывает переинициализацию ~15 мс.")
                    color: drawer.theme.drawerFaint
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2.3
                    lineHeight: 1.12
                }
            }
        }

        // Compressor (DRC note + jump to Monitor tab)
        Card {
            id: compCard
            theme: drawer.theme
            width: pcCards.inner * 0.165
            height: pcCards.height
            title: drawer.t("drc.title_short", "DRC")
            ready: drawer.compData !== null
            pendingText: drawer.sc3.connected ? drawer.t("mic.comp.monitor_only", "нет на пути в ПК")
                                              : drawer.t("common.later", "Загрузка…")
            pendingNote: drawer.sc3.connected ? drawer.t("mic.comp.pending_note", "") : ""
            badge: ready && drawer.compData.on === false ? drawer.t("drc.off", "выкл") : drawer.t("drc.on", "вкл")
            badgeOn: drawer.compData ? drawer.compData.on !== false : false

            Item {
                CompGraph {
                    id: compGraph
                    theme: drawer.theme
                    threshold: drawer.compData.threshold
                    ratio: drawer.compData.ratio
                    knee: drawer.compData.knee
                    input: drawer.compData.input
                    width: 68
                    height: 68
                }
                Column {
                    x: compGraph.width + 8
                    width: parent.width - x
                    spacing: 2
                    Text {
                        text: drawer.t("mic.comp.reduction", "Сжатие")
                        color: drawer.theme.drawerDim
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 1.5
                    }
                    Text {
                        text: drawer.compData.reduction.value
                        color: drawer.theme.accent
                        font.family: drawer.theme.fontValue
                        font.pixelSize: drawer.ts + 4
                        font.bold: true
                    }
                }
                Grid {
                    y: compGraph.height + 10
                    width: parent.width
                    columns: 2
                    columnSpacing: 8
                    rowSpacing: 2
                    readonly property real cw: (width - columnSpacing) / 2
                    Repeater {
                        model: drawer.compData.rows || []
                        delegate: ParamRow {
                            required property var modelData
                            theme: drawer.theme
                            width: parent.cw
                            row: modelData
                        }
                    }
                }
                SmallBtn {
                    y: parent.height - height
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: drawer.t("mic.comp.open_monitor", "Вкладка «Монитор» →")
                    onClicked: drawer.activeTab = "mon"
                }
            }
        }

        // MIC Trim (0xAC) using ParamRow with dblClickValue: 0 + holdDraft so dblclick never gets overwritten
        Card {
            id: gainCard
            theme: drawer.theme
            width: pcCards.inner * 0.165
            height: pcCards.height
            title: drawer.t("mic.trim_title", "Поправка MIC")
            ready: drawer.gainData !== null

            Item {
                id: gainBody
                readonly property real curDb: drawer.gainData.db !== undefined
                    ? Number(drawer.gainData.db)
                    : Number(drawer.sc3.trimMic || 0)
                readonly property real shownDb: trimRow.showingDraft ? trimRow.draftVal : curDb

                Text {
                    text: drawer.dB(gainBody.shownDb)
                    color: trimRow.showingDraft ? drawer.theme.accent : drawer.theme.drawerText
                    font.family: drawer.theme.fontValue
                    font.pixelSize: drawer.ts + 11
                    font.bold: true
                    font.features: { "tnum": 1 }
                }
                Text {
                    y: 36
                    width: parent.width
                    text: drawer.t("mic.trim_pc_note", "Сухой голос в USB после ползунка")
                    wrapMode: Text.WordWrap
                    color: drawer.theme.drawerDim
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 1.5
                    lineHeight: 1.1
                }
                Column {
                    visible: drawer.gainData.peak !== undefined
                    y: 88
                    spacing: 1
                    Text {
                        text: drawer.t("mic.peak_now", "Пик")
                        color: drawer.theme.drawerDim
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 1
                    }
                    Text {
                        text: drawer.gainData.peak || ""
                        color: drawer.theme.drawerText
                        font.family: drawer.theme.fontValue
                        font.pixelSize: drawer.ts + 1
                        font.bold: true
                    }
                }
                Text {
                    y: 142
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.t("mic.trim.clip_warning", "Внимание: после 0xAC идёт 0xB0 (+5 дБ) без лимитера.")
                    color: drawer.theme.accent
                    opacity: 0.85
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                    lineHeight: 1.15
                }
                Item {
                    y: parent.height - 56
                    width: parent.width
                    height: 52
                    ParamRow {
                        id: trimRow
                        objectName: "micTrimParamRow"
                        theme: drawer.theme
                        width: parent.width
                        label: "0xAC"
                        value: drawer.dB(gainBody.curDb)
                        valueFormatter: v => drawer.dB(v)
                        interactive: drawer.canWriteSafe
                        minVal: -20
                        maxVal: 10
                        step: 0.5
                        dblClickValue: 0
                        rawValue: gainBody.curDb
                        fraction: Math.max(0, Math.min(1, (rawValue + 20) / 30))
                        centre: 20 / 30
                        onValueCommitted: v => drawer.commitParams([["mic.trim", Math.round(v * 2) / 2]])
                    }
                    Text { x: 0; y: 34; text: "−20"; color: drawer.theme.drawerFaint; font.family: drawer.theme.fontValue; font.pixelSize: 11 }
                    Text { x: trimRow.width * (20 / 30) - implicitWidth / 2; y: 34; text: "0"; color: drawer.theme.drawerFaint; font.family: drawer.theme.fontValue; font.pixelSize: 11 }
                    Text { anchors.right: parent.right; y: 34; text: "+10"; color: drawer.theme.drawerFaint; font.family: drawer.theme.fontValue; font.pixelSize: 11 }
                }
            }
        }
    }

    // Small action button inside compCard when compCard is pending (live app)
    SmallBtn {
        visible: drawer.activeTab === "pc" && !compCard.ready
        x: pcCards.x + eqEditor.width + gateCard.width + 2 * pcCards.spacing + (compCard.width - width) / 2
        y: pcCards.y + pcCards.height - height - 22
        z: 2
        text: drawer.t("mic.comp.open_monitor_short", "К монитору →")
        onClicked: drawer.activeTab = "mon"
    }

    // =========================================================================
    // TAB: "mon" (Headphones only)
    // =========================================================================
    Row {
        id: monCards
        visible: drawer.activeTab === "mon"
        y: 36
        height: drawer.bodyHeight - 36
        spacing: 14
        readonly property real inner: drawer.innerWidth - 2 * spacing

        EqEditor {
            id: monEqEditor
            theme: drawer.theme
            sc3: drawer.sc3
            prefix: "mon_eq"
            pregainObjectName: "monEqPregainRow"
            width: monCards.inner * 0.36
            height: monCards.height
            title: drawer.t("mic.mon_eq_title", "EQ монитора") + " (0xA5)"
            eqData: drawer.monEqData
            editable: drawer.canWriteFull
            tierRequired: "dsp_full"
            pendingNoteText: drawer.t("drc.loading_node", "Чтение узла {node}…").replace("{node}", "0xA5")
            noteText: drawer.canWriteFull
                ? drawer.t("eq.mon_note", "EQ монитора влияет только на наушники.")
                : drawer.t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
            useExternalCommit: true
            manualBatch: drawer.isManualBatch
            onParamsRequested: changes => drawer.commitParams(changes)
        }

        DrcCard {
            id: drcMonCard
            theme: drawer.theme
            sc3: drawer.sc3
            prefix: "drc_mon"
            width: monCards.inner * 0.28
            height: monCards.height
            title: drawer.t("drc.mon_title", "DRC монитора") + " (0x9E)"
            drcData: drawer.drcMonData
            editable: drawer.canWriteFull
            pendingNoteText: drawer.t("drc.loading_node", "Чтение узла {node}…").replace("{node}", "0x9E")
            noteText: drawer.canWriteFull
                ? drawer.t("drc.mon_only_note", "DRC микрофона работает только в мониторе.")
                : drawer.t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
            useExternalCommit: true
            onParamsRequested: changes => drawer.commitParams(changes)
        }

        EqEditor {
            id: recEqEditor
            theme: drawer.theme
            sc3: drawer.sc3
            prefix: "rec_eq"
            pregainObjectName: "recEqPregainRow"
            width: monCards.inner * 0.36
            height: monCards.height
            title: drawer.t("mic.rec_eq_title", "Post-EQ") + " (0xA6)"
            eqData: drawer.recEqData
            editable: drawer.canWriteFull
            tierRequired: "dsp_full"
            pendingNoteText: drawer.t("drc.loading_node", "Чтение узла {node}…").replace("{node}", "0xA6")
            noteText: drawer.t("eq.rec_note", "Post-EQ (0xA6): в V22 идёт только на внутренний DAC (не в USB-запись).")
            useExternalCommit: true
            manualBatch: drawer.isManualBatch
            onParamsRequested: changes => drawer.commitParams(changes)
        }
    }

    // =========================================================================
    // TAB: "hw" (Strictly READ-ONLY PGA1 0x06, ADC1 0x07, AGC1 0x08)
    // =========================================================================
    Row {
        id: hwCards
        visible: drawer.activeTab === "hw"
        y: 36
        height: drawer.bodyHeight - 36
        spacing: 14
        readonly property real inner: drawer.innerWidth - 2 * spacing

        component KvRow: Item {
            property string k: ""
            property string v: ""
            width: parent ? parent.width : 100
            height: 24
            Text {
                text: parent.k
                color: drawer.theme.drawerDim
                font.family: drawer.theme.fontUi
                font.pixelSize: drawer.ts - 1
            }
            Text {
                anchors.right: parent.right
                text: parent.v
                color: drawer.theme.drawerText
                font.family: drawer.theme.fontValue
                font.pixelSize: drawer.ts - 0.5
                font.bold: true
            }
            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 1
                color: drawer.theme.graphGrid
            }
        }

        Card {
            theme: drawer.theme
            width: hwCards.inner / 3
            height: hwCards.height
            title: drawer.t("mic.hw.pga", "Предусилитель PGA") + " (0x06)"
            ready: !!(drawer.hwData && drawer.hwData.pga1)
            pendingNote: drawer.t("mic.hw.readonly_note", "Только чтение — блоки 0x06–0x08")

            Item {
                Column {
                    width: parent.width
                    spacing: 4
                    readonly property var p: drawer.hwData.pga1
                    KvRow { k: drawer.t("mic.hw.mic1_gain", "Усиление MIC1"); v: (parent.p.mic1GainDb !== null && parent.p.mic1GainDb !== undefined ? drawer.dB(parent.p.mic1GainDb) : "?") + (parent.p.mic1En ? "" : drawer.t("unit.off_paren", " (выкл)")) }
                    KvRow { k: drawer.t("mic.hw.mic1_boost", "Буст MIC1"); v: String(parent.p.mic1Boost || "—") }
                    KvRow { k: drawer.t("mic.hw.mic2_gain", "Усиление MIC2"); v: (parent.p.mic2GainDb !== null && parent.p.mic2GainDb !== undefined ? drawer.dB(parent.p.mic2GainDb) : "?") + (parent.p.mic2En ? "" : drawer.t("unit.off_paren", " (выкл)")) }
                    KvRow { k: drawer.t("mic.hw.mic2_boost", "Буст MIC2"); v: String(parent.p.mic2Boost || "—") }
                    KvRow { k: "Line select"; v: String(parent.p.micLineSel) }
                    KvRow { k: "Pins (MIC1 / MIC2)"; v: String(parent.p.mic1Pin) + " / " + String(parent.p.mic2Pin) }
                }
            }
        }

        Card {
            theme: drawer.theme
            width: hwCards.inner / 3
            height: hwCards.height
            title: drawer.t("mic.hw.adc", "АЦП") + " (0x07)"
            ready: !!(drawer.hwData && drawer.hwData.adc)
            pendingNote: drawer.t("mic.hw.readonly_note", "Только чтение — блоки 0x06–0x08")

            Item {
                Column {
                    width: parent.width
                    spacing: 4
                    readonly property var a: drawer.hwData.adc
                    KvRow { k: drawer.t("mic.hw.adc_vol_l", "Громкость Л"); v: parent.a.volLDb !== null && parent.a.volLDb !== undefined ? drawer.dB(parent.a.volLDb) : "−∞" }
                    KvRow { k: drawer.t("mic.hw.adc_vol_r", "Громкость П"); v: parent.a.volRDb !== null && parent.a.volRDb !== undefined ? drawer.dB(parent.a.volRDb) : "−∞" }
                    KvRow { k: drawer.t("mic.hw.adc_sr", "Частота дискретизации"); v: parent.a.sampleRate ? parent.a.sampleRate + " Hz" : "?" }
                    KvRow { k: drawer.t("mic.hw.adc_hpf", "Фильтр ВЧ (HPF)"); v: String(parent.a.hpf || "—") }
                    KvRow { k: drawer.t("mic.hw.adc_dc_blocker", "Блокер DC"); v: parent.a.dcBlocker ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.") }
                    KvRow { k: drawer.t("mic.hw.adc_mute", "Флаг mute АЦП"); v: parent.a.mute ? drawer.t("common.yes", "Да") : drawer.t("common.no", "Нет") }
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.t("mic.hw.adc_write_warning", "")
                    color: drawer.theme.accent
                    opacity: 0.85
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                    lineHeight: 1.15
                }
            }
        }

        Card {
            theme: drawer.theme
            width: hwCards.inner / 3
            height: hwCards.height
            title: drawer.t("mic.hw.agc", "АРУ (AGC)") + " (0x08)"
            ready: !!(drawer.hwData && drawer.hwData.agc)
            pendingNote: drawer.t("mic.hw.readonly_note", "Только чтение — блоки 0x06–0x08")

            Item {
                Column {
                    width: parent.width
                    spacing: 4
                    readonly property var g: drawer.hwData.agc
                    KvRow { k: drawer.t("mic.hw.agc_mode", "Режим"); v: parent.g.enabled ? String(parent.g.mode) : drawer.t("common.off", "Выкл.") }
                    KvRow { k: drawer.t("mic.hw.agc_target", "Целевой уровень"); v: String(parent.g.targetLevel) }
                    KvRow { k: drawer.t("mic.hw.agc_max_level", "Макс. уровень"); v: String(parent.g.maxLevel) }
                    KvRow { k: drawer.t("mic.hw.agc_gain_range", "Диапазон усиления"); v: String(parent.g.minGain) + " … " + String(parent.g.maxGain) }
                    KvRow { k: drawer.t("mic.hw.agc_gate", "Гейт AGC"); v: (parent.g.gateEn ? drawer.t("common.on", "Вкл.") : drawer.t("common.off", "Выкл.")) + " · " + String(parent.g.gateThreshold) }
                }
            }
        }
    }
}
