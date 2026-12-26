import QtQuick

// One parameter in a drawer: name, value, and a thin bar showing where the value
// sits in its range. `centre` > 0 makes the bar bipolar around that fraction.
// `row` fills it from one row of drawer data: { label, value, fraction, centre? }
// (sc3.dsp, see design/panel/scenes/demo-dsp.js); explicit properties win over it.
Item {
    id: param
    required property Tokens theme
    property var row: null
    property string label: row ? row.label || "" : ""
    property string value: row ? row.value || "" : ""
    property real fraction: row ? row.fraction || 0 : 0.5
    property real centre: row ? row.centre || 0 : 0
    property bool active: false        // the parameter being edited: accent bar
    property bool interactive: false
    property real minVal: 0
    property real maxVal: 1
    property real step: 0.01
    property real rawValue: 0
    property var dblClickValue: undefined
    property var valueFormatter: null
    readonly property bool dragging: dragArea.pressed
    property bool holdDraft: false
    property bool dblHandled: false
    property real draftVal: rawValue
    readonly property bool showingDraft: interactive && (dragArea.pressed || holdDraft)
    signal valueEdited(real val)
    signal valueCommitted(real val)

    Timer {
        id: draftHoldTimer
        interval: 1200
        repeat: false
        onTriggered: param.holdDraft = false
    }

    onRawValueChanged: {
        if (!dragArea.pressed) {
            if (param.holdDraft) {
                draftHoldTimer.stop();
                param.holdDraft = false;
            }
            draftVal = rawValue;
        }
    }

    function clampSnap(v) {
        const span = maxVal - minVal;
        if (span <= 0) return minVal;
        const s = step > 0 ? step : span / 100;
        const snapped = Math.round((v - minVal) / s) * s + minVal;
        const clamped = Math.max(minVal, Math.min(maxVal, snapped));
        return Math.round(clamped * 1000) / 1000;
    }
    function valAtX(x) {
        const frac = Math.max(0, Math.min(1, x / Math.max(1, track.width)));
        return clampSnap(minVal + frac * (maxVal - minVal));
    }

    readonly property real shownFraction: {
        if (param.showingDraft && maxVal > minVal)
            return Math.max(0, Math.min(1, (draftVal - minVal) / (maxVal - minVal)));
        return Math.max(0, Math.min(1, fraction));
    }

    implicitHeight: 31
    readonly property real lo: Math.min(centre, shownFraction)
    readonly property real hi: Math.max(centre, shownFraction)

    activeFocusOnTab: interactive
    Accessible.role: interactive ? Accessible.Slider : Accessible.StaticText
    Accessible.name: param.label

    Keys.onPressed: event => {
        if (!param.interactive || param.maxVal <= param.minVal)
            return;
        let next = param.rawValue;
        const s = param.step > 0 ? param.step : 0.01;
        if (event.key === Qt.Key_Right || event.key === Qt.Key_Up)
            next = param.clampSnap(param.rawValue + s);
        else if (event.key === Qt.Key_Left || event.key === Qt.Key_Down)
            next = param.clampSnap(param.rawValue - s);
        else if (event.key === Qt.Key_Home)
            next = param.minVal;
        else if (event.key === Qt.Key_End)
            next = param.maxVal;
        else
            return;
        param.draftVal = next;
        param.holdDraft = true;
        draftHoldTimer.restart();
        param.valueEdited(next);
        param.valueCommitted(next);
        event.accepted = true;
    }

    FocusRing {
        visible: param.interactive && param.activeFocus
        theme: param.theme
        x: -3
        y: 13
        width: param.width + 6
        height: 18
        radius: 3
    }

    Text {
        text: param.label
        color: param.theme.drawerDim
        font.family: param.theme.fontUi
        font.pixelSize: param.theme.uiTextSize - 0.5
    }
    Text {
        anchors.right: parent.right
        text: (param.showingDraft && param.valueFormatter)
              ? param.valueFormatter(param.draftVal)
              : param.value
        color: param.active || param.showingDraft ? param.theme.accent : param.theme.drawerText
        font.family: param.theme.fontValue
        font.pixelSize: param.theme.uiTextSize
        font.bold: true
        font.features: { "tnum": 1 }
    }
    Rectangle {
        id: track
        y: 21
        width: parent.width
        height: param.interactive ? 4 : 3
        radius: param.theme.uiRadius === 0 ? 0 : height / 2
        color: param.theme.barTrack
    }
    Rectangle {
        x: track.width * param.lo
        y: track.y
        width: Math.max(2, track.width * (param.hi - param.lo))
        height: track.height
        radius: track.radius
        color: param.active || param.showingDraft || (param.interactive && dragArea.containsMouse)
               ? param.theme.accent : param.theme.barFill
    }
    Rectangle {   // zero mark of a bipolar bar
        visible: param.centre > 0
        x: track.width * param.centre - 0.5
        y: track.y - 2
        width: 1
        height: track.height + 4
        color: param.theme.drawerDim
    }
    Rectangle {   // thumb handle when interactive
        visible: param.interactive
        x: Math.max(0, Math.min(track.width - width, track.width * param.shownFraction - width / 2))
        y: track.y + track.height / 2 - height / 2
        width: dragArea.containsMouse || dragArea.pressed ? 11 : 9
        height: width
        radius: width / 2
        color: dragArea.pressed ? param.theme.accentLight : param.theme.accent
        border.width: 1
        border.color: param.theme.graphBg
    }
    MouseArea {
        id: dragArea
        property real wheelAccum: 0
        x: 0
        y: 12
        width: param.width
        height: 20
        enabled: param.interactive && param.maxVal > param.minVal
        hoverEnabled: param.interactive
        preventStealing: true
        cursorShape: param.interactive ? Qt.PointingHandCursor : Qt.ArrowCursor
        onPressed: mouse => {
            param.forceActiveFocus();
            param.dblHandled = false;
            const v = param.valAtX(mouse.x);
            param.draftVal = v;
            param.valueEdited(v);
        }
        onPositionChanged: mouse => {
            if (!pressed || param.dblHandled) return;
            const v = param.valAtX(mouse.x);
            if (Math.abs(v - param.draftVal) >= 1e-6) {
                param.draftVal = v;
                param.valueEdited(v);
            }
        }
        onDoubleClicked: mouse => {
            if (param.dblClickValue === undefined || param.dblClickValue === null)
                return;
            const num = Number(param.dblClickValue);
            if (!isFinite(num))
                return;
            const v = param.clampSnap(num);
            param.dblHandled = true;
            param.draftVal = v;
            param.holdDraft = true;
            draftHoldTimer.restart();
            param.valueEdited(v);
            param.valueCommitted(v);
            mouse.accepted = true;
        }
        onReleased: mouse => {
            if (param.dblHandled) {
                param.dblHandled = false;
                return;
            }
            const v = param.valAtX(mouse.x);
            param.draftVal = v;
            param.holdDraft = true;
            draftHoldTimer.restart();
            param.valueCommitted(v);
        }
        onCanceled: {
            param.dblHandled = false;
            draftHoldTimer.stop();
            param.holdDraft = false;
            param.draftVal = param.rawValue;
        }
        onWheel: wheel => {
            wheelAccum += wheel.angleDelta.y;
            const notches = wheelAccum >= 0 ? Math.floor(wheelAccum / 120) : Math.ceil(wheelAccum / 120);
            if (notches !== 0) {
                wheelAccum -= notches * 120;
                const s = param.step > 0 ? param.step : 0.01;
                const v = param.clampSnap(param.rawValue + notches * s);
                if (Math.abs(v - param.rawValue) >= 1e-6) {
                    param.draftVal = v;
                    param.holdDraft = true;
                    draftHoldTimer.restart();
                    param.valueEdited(v);
                    param.valueCommitted(v);
                }
            }
            wheel.accepted = true;
        }
    }
}
