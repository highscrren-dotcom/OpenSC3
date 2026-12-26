import QtQuick

// Thin strip under the body, outside it: software trims for MIC (0xAC) and LINE IN (0xAE),
// hardware-only captions for HEADPHONE/LINE OUT, plus compact DSP load pill, A/B toggle,
// and Mix/Routing drawer toggle button.
Rectangle {
    id: strip
    required property Tokens theme
    required property QtObject sc3
    required property real panelW
    property real panelX: 0
    property var keyX: [0.291, 0.430, 0.570, 0.709]
    property string forcedTip: ""
    property bool routingOpen: false
    signal routingClicked()

    function t(k, fallback) {
        void(strip.sc3.lang);
        const s = strip.sc3 && strip.sc3.tr ? strip.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    readonly property bool frozen: sc3.frozen
    readonly property bool offline: !sc3.connected
    readonly property bool writable: (sc3.writeTier || "off") !== "off"
    readonly property int cpuPct: sc3.dspLoadPct !== undefined ? sc3.dspLoadPct : -1
    readonly property int ramPct: sc3.dspRamPct !== undefined ? sc3.dspRamPct : -1
    readonly property int cpuCeiling: (sc3.config && sc3.config.safety && sc3.config.safety.cpu_ceiling_pct !== undefined)
        ? Number(sc3.config.safety.cpu_ceiling_pct) : 92
    readonly property int ramCeiling: (sc3.config && sc3.config.safety && sc3.config.safety.ram_ceiling_pct !== undefined)
        ? Number(sc3.config.safety.ram_ceiling_pct) : 88
    readonly property bool abOn: !!sc3.abActive

    function cx(f) { return f * panelW - panelX; }
    function known(name) { return !(sc3.unknown && sc3.unknown[name] === true); }

    implicitHeight: 40
    radius: theme.uiRadius + 2
    color: theme.stripBg
    border.width: 1
    border.color: theme.stripEdge

    component Caption: Text {
        color: strip.theme.stripText
        font.family: strip.theme.fontUi
        font.pixelSize: strip.theme.uiTextSize - 1
        anchors.verticalCenter: parent ? parent.verticalCenter : undefined
    }

    readonly property string captionNote: strip.offline || strip.frozen || strip.writable
                                          ? "" : strip.t("trim.write_off", "запись выключена")
    Caption {
        x: strip.cx(0.062)
        text: strip.t("trim.caption", "Поправка к ползункам")
        anchors.verticalCenterOffset: strip.captionNote !== "" ? -7 : 0
    }
    Caption {
        visible: strip.captionNote !== ""
        x: strip.cx(0.062)
        text: strip.captionNote
        color: Qt.darker(strip.theme.stripText, 1.35)
        font.pixelSize: strip.theme.uiTextSize - 2
        anchors.verticalCenterOffset: 8
    }

    // MIC (0xAC)
    Item {
        id: micCell
        readonly property real column: strip.cx(strip.keyX[0])
        x: column - width / 2
        width: micKnob.width
        height: strip.height
        TrimKnob {
            id: micKnob
            objectName: "trimMic"
            theme: strip.theme
            anchors.verticalCenter: parent.verticalCenter
            opacity: strip.frozen || strip.offline ? 0.45 : 1
            knobSize: 24
            textSize: 13
            db: strip.sc3.trimMic
            known: strip.known("trimMic")
            unitText: strip.t("unit.db", "дБ")
            accessibleTitle: strip.t("trim.accessible_mic", "Поправка MIC")
            interactive: known && !strip.frozen && !strip.offline
            writable: strip.writable
            pending: strip.sc3.trimMicPending
            onChangeRequested: v => strip.sc3.setMicTrim(v)
            onRefused: strip.showTip("trim-off")
            onHoveredChanged: strip.hover(hovered, "trim-mic")
        }
        LockBadge {
            visible: strip.frozen
            theme: strip.theme
            size: 18
            x: -width - 8
            anchors.verticalCenter: parent.verticalCenter
        }
    }

    // LINE IN (0xAE) — unlocked when writeTier !== "off" with unverified-probe warning tooltip
    Item {
        id: lineCell
        readonly property real column: strip.cx(strip.keyX[1])
        x: column - width / 2
        width: lineKnob.width
        height: strip.height
        TrimKnob {
            id: lineKnob
            objectName: "trimLineIn"
            theme: strip.theme
            anchors.verticalCenter: parent.verticalCenter
            opacity: strip.frozen || strip.offline || !strip.writable ? 0.55 : 1
            knobSize: 24
            textSize: 13
            db: strip.sc3.trimLineIn
            known: strip.known("trimLineIn")
            unitText: strip.t("unit.db", "дБ")
            accessibleTitle: strip.t("trim.accessible_linein", "Поправка LINE IN")
            interactive: known && !strip.frozen && !strip.offline
            writable: strip.writable
            onChangeRequested: v => {
                if (strip.sc3 && strip.sc3.patchParams)
                    strip.sc3.patchParams([["line.trim", v]]);
            }
            onRefused: strip.showTip("trim-off")
            onHoveredChanged: strip.hover(hovered, "trim-linein")
        }
        LockBadge {
            visible: strip.frozen
            theme: strip.theme
            size: 18
            x: -width - 8
            anchors.verticalCenter: parent.verticalCenter
        }
    }

    // HEADPHONE and LINE OUT: hardware only
    Repeater {
        model: strip.frozen ? [] : [2, 3]
        delegate: Row {
            required property int modelData
            x: strip.cx(strip.keyX[modelData]) - width / 2
            anchors.verticalCenter: parent.verticalCenter
            spacing: 5
            opacity: 0.8
            Glyph {
                anchors.verticalCenter: parent.verticalCenter
                size: 14
                stroke: 2.2
                color: strip.theme.stripText
                strokePath: Icons.lockStroke
                fillPath: Icons.lockFill
            }
            Caption { text: strip.t("trim.hw_only", "на корпусе") }
        }
    }

    // On air notice
    Caption {
        visible: strip.frozen
        x: strip.cx(0.515)
        text: strip.sc3.live === "on"
              ? strip.t("trim.frozen_onair", "Идёт эфир — запись выключена")
              : strip.t("trim.frozen_unknown", "Эфир не определён — запись выключена")
        color: strip.theme.headerText
    }

    // Right-side controls: DSP load pill, A/B toggle, Mix/Routing button
    Row {
        id: rightTools
        anchors.right: parent.right
        anchors.rightMargin: 10
        anchors.verticalCenter: parent.verticalCenter
        spacing: 6

        // DSP XX% pill (amber near ceiling, red > config.safety.cpu_ceiling_pct; hidden when < 0)
        Rectangle {
            id: dspPill
            objectName: "dspLoadPill"
            visible: strip.cpuPct >= 0
            height: 24
            width: dspTxt.implicitWidth + 14
            radius: 12
            readonly property bool hot: strip.cpuPct > strip.cpuCeiling
            readonly property bool warm: strip.cpuPct > Math.max(50, strip.cpuCeiling - 7)
            color: hot ? Qt.alpha(strip.theme.warn, 0.18)
                 : warm ? Qt.alpha(strip.theme.accent, 0.18)
                 : strip.theme.headerChip
            border.width: 1
            border.color: hot ? Qt.alpha(strip.theme.warn, 0.75)
                        : warm ? Qt.alpha(strip.theme.accent, 0.75)
                        : strip.theme.headerChipBorder
            Accessible.role: Accessible.StaticText
            Accessible.name: strip.t("trim.dsp_tip_title", "Нагрузка DSP") + " " + strip.cpuPct + "%"
            Text {
                id: dspTxt
                anchors.centerIn: parent
                text: strip.t("trim.dsp", "DSP") + " " + strip.cpuPct + "%"
                color: dspPill.hot ? strip.theme.warn
                     : dspPill.warm ? strip.theme.accent
                     : strip.theme.stripText
                font.family: strip.theme.fontValue
                font.pixelSize: strip.theme.uiTextSize - 2
                font.bold: dspPill.warm || dspPill.hot
                font.features: { "tnum": 1 }
            }
            MouseArea {
                anchors.fill: parent
                hoverEnabled: true
                onContainsMouseChanged: strip.hover(containsMouse, "dsp")
            }
        }

        // A/B toggle button
        Rectangle {
            id: abBtn
            objectName: "abToggle"
            height: 24
            width: abTxt.implicitWidth + 14
            radius: strip.theme.uiRadius === 0 ? 0 : 4
            opacity: strip.offline || strip.frozen || !strip.writable ? 0.45 : 1
            color: strip.abOn ? Qt.alpha(strip.theme.accent, 0.2)
                 : abArea.containsMouse || abBtn.activeFocus ? strip.theme.menuHover : strip.theme.headerChip
            border.width: 1
            border.color: strip.abOn || abBtn.activeFocus ? strip.theme.accent : strip.theme.headerChipBorder
            activeFocusOnTab: !strip.offline && !strip.frozen && strip.writable
            Accessible.role: Accessible.Button
            Accessible.name: strip.t("trim.ab", "A/B")
            Keys.onReturnPressed: event => {
                if (!strip.offline && !strip.frozen && strip.writable && strip.sc3 && strip.sc3.abToggle)
                    strip.sc3.abToggle();
                event.accepted = true;
            }
            Keys.onSpacePressed: event => {
                if (!strip.offline && !strip.frozen && strip.writable && strip.sc3 && strip.sc3.abToggle)
                    strip.sc3.abToggle();
                event.accepted = true;
            }
            Text {
                id: abTxt
                anchors.centerIn: parent
                text: strip.t("trim.ab", "A/B")
                color: strip.abOn ? strip.theme.accent : strip.theme.headerText
                font.family: strip.theme.fontUi
                font.pixelSize: strip.theme.uiTextSize - 2
                font.bold: true
            }
            MouseArea {
                id: abArea
                anchors.fill: parent
                enabled: !strip.offline && !strip.frozen && strip.writable
                hoverEnabled: true
                cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                onClicked: {
                    if (strip.sc3 && strip.sc3.abToggle) strip.sc3.abToggle();
                }
            }
        }

        // Mix / Routing button
        Rectangle {
            id: mixBtn
            objectName: "mixButton"
            height: 24
            width: mixTxt.implicitWidth + 16
            radius: strip.theme.uiRadius === 0 ? 0 : 4
            color: strip.routingOpen ? Qt.alpha(strip.theme.accent, 0.2)
                 : mixArea.containsMouse || mixBtn.activeFocus ? strip.theme.menuHover : strip.theme.headerChip
            border.width: 1
            border.color: strip.routingOpen || mixBtn.activeFocus ? strip.theme.accent : strip.theme.headerChipBorder
            activeFocusOnTab: true
            Accessible.role: Accessible.Button
            Accessible.name: strip.t("trim.mix", "Микс")
            Keys.onReturnPressed: event => { strip.routingClicked(); event.accepted = true; }
            Keys.onSpacePressed: event => { strip.routingClicked(); event.accepted = true; }
            Text {
                id: mixTxt
                anchors.centerIn: parent
                text: strip.t("trim.mix", "Микс")
                color: strip.routingOpen ? strip.theme.accent : strip.theme.headerText
                font.family: strip.theme.fontUi
                font.pixelSize: strip.theme.uiTextSize - 2
                font.bold: strip.routingOpen
            }
            MouseArea {
                id: mixArea
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: strip.routingClicked()
            }
        }
    }

    // Tooltips above the strip
    property string hoverTip: ""
    property string pressTip: ""
    readonly property string tipId: forcedTip !== "" ? forcedTip : pressTip !== "" ? pressTip
                                  : micKnob.dragging || lineKnob.dragging ? "" : hoverTip
    function hover(on, id) {
        if (on)
            hoverTip = id;
        else if (hoverTip === id)
            hoverTip = "";
    }
    function showTip(id) {
        pressTip = id;
        pressTipTimer.restart();
    }
    Timer {
        id: pressTipTimer
        interval: 4000
        onTriggered: strip.pressTip = ""
    }
    function tipInfo(id) {
        switch (id) {
        case "dsp": return strip.cpuPct >= 0 ? {
            cell: dspPill, lock: false, centerX: rightTools.x + dspPill.x + dspPill.width / 2,
            title: strip.t("trim.dsp_tip_title", "Нагрузка DSP"),
            text: strip.ramPct >= 0
                ? strip.t("trim.dsp_tip_text", "CPU {cpu}% (лимит {cpu_max}%) · RAM {ram}% (лимит {ram_max}%)")
                    .replace("{cpu}", strip.cpuPct)
                    .replace("{cpu_max}", strip.cpuCeiling)
                    .replace("{ram}", strip.ramPct)
                    .replace("{ram_max}", strip.ramCeiling)
                : strip.t("trim.dsp_tip_cpu_only", "CPU {cpu}% (лимит {cpu_max}%)")
                    .replace("{cpu}", strip.cpuPct)
                    .replace("{cpu_max}", strip.cpuCeiling)
        } : null;
        case "trim-off": return {
            cell: micCell, lock: true,
            title: strip.t("trim.tip_off_title", "Запись в SC3 выключена — включите в настройках"),
            text: strip.t("trim.tip_off_text", "шестерёнка в шапке → Уровень записи")
        };
        case "trim-mic": return strip.writable && micKnob.interactive ? {
            cell: micCell, lock: false,
            title: strip.t("trim.tip_mic_title", "Поправка MIC — в ПК, после ползунка"),
            text: strip.t("trim.tip_mic_text", "тяните вверх-вниз или крутите колёсиком, шаг 0,5 дБ\nдвойной щелчок — 0 дБ · в наушниках не слышно")
        } : null;
        case "trim-linein": return {
            cell: lineCell, lock: !strip.writable,
            title: strip.t("trim.tip_linein_title", "Поправка LINE IN (0xAE) — в V22 не в USB"),
            text: strip.t("trim.tip_linein_text", "в стоке V22 узел 0xAE не влияет на захват USB (только DAC) · шаг 0,5 дБ")
        };
        }
        return null;
    }
    Tip {
        id: tip
        objectName: "trimTip"
        readonly property var info: strip.tipInfo(strip.tipId)
        readonly property Item cell: info ? info.cell : micCell
        readonly property real anchorX: info && info.centerX !== undefined ? info.centerX : (cell.x + 12)
        visible: info !== null
        theme: strip.theme
        arrow: "down"
        lock: info ? info.lock : false
        title: info ? info.title : ""
        text: info ? info.text : ""
        x: Math.max(0, Math.min(strip.width - width, anchorX - width / 2))
        y: -height - 4
    }
}
