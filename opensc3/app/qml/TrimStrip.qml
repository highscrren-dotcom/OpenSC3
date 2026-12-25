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
        text: strip.sc3.lang === "en" ? "Fader trims" : "Поправка к ползункам"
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
            unitText: strip.sc3 && strip.sc3.tr ? strip.sc3.tr("unit.db") : "dB"
            accessibleTitle: strip.sc3 && strip.sc3.tr ? strip.sc3.tr("trim.accessible_mic") : "MIC trim"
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
            unitText: strip.sc3 && strip.sc3.tr ? strip.sc3.tr("unit.db") : "dB"
            accessibleTitle: strip.sc3 && strip.sc3.tr ? strip.sc3.tr("trim.accessible_linein") : "LINE IN trim"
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
              ? (strip.sc3.lang === "en" ? "On air — writes disabled" : "Идёт эфир — запись выключена")
              : (strip.sc3.lang === "en" ? "Live unknown — writes disabled" : "Эфир не определён — запись выключена")
        color: strip.theme.headerText
    }

    // Right-side controls: DSP load pill, A/B toggle, Mix/Routing button
    Row {
        id: rightTools
        anchors.right: parent.right
        anchors.rightMargin: 10
        anchors.verticalCenter: parent.verticalCenter
        spacing: 6

        // DSP XX% pill (amber > 85%, red > 92%; hidden when < 0)
        Rectangle {
            id: dspPill
            objectName: "dspLoadPill"
            visible: strip.cpuPct >= 0
            height: 24
            width: dspTxt.implicitWidth + 14
            radius: 12
            readonly property bool hot: strip.cpuPct > 92
            readonly property bool warm: strip.cpuPct > 85
            color: hot ? Qt.alpha(strip.theme.warn, 0.18)
                 : warm ? Qt.alpha(strip.theme.accent, 0.18)
                 : strip.theme.headerChip
            border.width: 1
            border.color: hot ? Qt.alpha(strip.theme.warn, 0.75)
                        : warm ? Qt.alpha(strip.theme.accent, 0.75)
                        : strip.theme.headerChipBorder
            Text {
                id: dspTxt
                anchors.centerIn: parent
                text: "DSP " + strip.cpuPct + "%"
                color: dspPill.hot ? strip.theme.warn
                     : dspPill.warm ? strip.theme.accent
                     : strip.theme.stripText
                font.family: strip.theme.fontValue
                font.pixelSize: strip.theme.uiTextSize - 2
                font.bold: dspPill.warm || dspPill.hot
                font.features: { "tnum": 1 }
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
                 : abArea.containsMouse ? strip.theme.menuHover : strip.theme.headerChip
            border.width: 1
            border.color: strip.abOn ? strip.theme.accent : strip.theme.headerChipBorder
            Accessible.role: Accessible.Button
            Accessible.name: strip.t("trim.ab", "A/B")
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
                 : mixArea.containsMouse ? strip.theme.menuHover : strip.theme.headerChip
            border.width: 1
            border.color: strip.routingOpen ? strip.theme.accent : strip.theme.headerChipBorder
            Accessible.role: Accessible.Button
            Accessible.name: strip.t("trim.mix", "Микс")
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
        case "trim-off": return {
            cell: micCell, lock: true,
            title: strip.sc3.lang === "en" ? "SC3 writing is off — enable in Settings" : "Запись в SC3 выключена — включите в настройках",
            text: strip.sc3.lang === "en" ? "gear icon in header → Write tier" : "шестерёнка в шапке → Уровень записи"
        };
        case "trim-mic": return strip.writable && micKnob.interactive ? {
            cell: micCell, lock: false,
            title: strip.sc3.lang === "en" ? "MIC trim — to PC, after fader" : "Поправка MIC — в ПК, после ползунка",
            text: strip.sc3.lang === "en"
                  ? "drag up/down or scroll wheel, step 0.5 dB\ndouble click — 0 dB · not heard in headphones"
                  : "тяните вверх-вниз или крутите колёсиком, шаг 0,5 дБ\nдвойной щелчок — 0 дБ · в наушниках не слышно"
        } : null;
        case "trim-linein": return {
            cell: lineCell, lock: !strip.writable,
            title: strip.sc3.lang === "en" ? "LINE IN trim (0xAE) — DAC only on V22" : "Поправка LINE IN (0xAE) — в V22 не в USB",
            text: strip.sc3.lang === "en"
                  ? "V22 routes 0xAE to internal DAC only, not USB capture · step 0.5 dB"
                  : "в стоке V22 узел 0xAE не влияет на захват USB (только DAC) · шаг 0,5 дБ"
        };
        }
        return null;
    }
    Tip {
        id: tip
        objectName: "trimTip"
        readonly property var info: strip.tipInfo(strip.tipId)
        readonly property Item cell: info ? info.cell : micCell
        visible: info !== null
        theme: strip.theme
        arrow: "down"
        lock: info ? info.lock : false
        title: info ? info.title : ""
        text: info ? info.text : ""
        x: cell.x + 12 - width / 2
        y: -height - 4
    }
}
