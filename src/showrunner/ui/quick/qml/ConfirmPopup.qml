import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// A question with a yes and a no, over a dimmed window. Escape answers no; `danger` colours the yes for a delete.
// An empty `yes` leaves the no alone, for something only said. `tick` adds a tick box that the question's owner keeps:
// `ticked` is drawn from it, and a click says `tickFlipped`. While its answer is looked for, `progress` (0 to 1) draws a
// bar and `ready` false holds the yes back; `warn` colours a text that says why it is held.
Popup {
    id: popup

    property string heading: ""
    property string text: ""
    property string yes: ""
    property string no: Strings.t("common.cancel")
    property string noKind: "ghost"
    property bool danger: false
    property bool answered: false
    property string tick: ""
    property bool ticked: false
    property bool ready: true
    property bool warn: false
    property real progress: -1

    signal accepted()
    signal rejected()
    signal tickFlipped(bool on)

    anchors.centerIn: Overlay.overlay
    width: Theme.dialog_width / 2 + Theme.space_2xl * 2
    padding: Theme.space_xl
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    onAboutToShow: answered = false
    onOpened: (yesButton.visible && yesButton.enabled ? yesButton : noButton).forceActiveFocus()
    // Escape closes the popup without a button; that is a no.
    onClosed: if (!answered) rejected()

    function answer(go) {
        answered = true
        close()
        if (go)
            accepted()
        else
            rejected()
    }

    Overlay.modal: Rectangle {
        color: Theme.ground
        opacity: Theme.dim_percent / 100  // the window stays readable behind the question
    }

    background: Rectangle {
        radius: Theme.radius_lg
        color: Theme.panel_2
        border.width: Theme.stroke
        border.color: Theme.line_strong
    }

    contentItem: ColumnLayout {
        spacing: Theme.space_lg

        UiText {
            Layout.fillWidth: true
            text: popup.heading
            font.pixelSize: Theme.text_lg
            font.weight: Font.Bold
            wrapMode: Text.WordWrap
            elide: Text.ElideNone
            Accessible.role: Accessible.Heading
        }

        UiText {
            Layout.fillWidth: true
            objectName: "confirmText"
            text: popup.text
            color: popup.warn ? Theme.change : Theme.ink
            wrapMode: Text.WordWrap
            elide: Text.ElideNone
        }

        ProgressLine {
            objectName: "confirmProgress"
            Layout.fillWidth: true
            visible: popup.progress >= 0
            value: popup.progress
        }

        RowLayout {
            Layout.fillWidth: true
            visible: popup.tick !== ""
            spacing: Theme.space_md

            Tick {
                objectName: "confirmTick"
                ticked: popup.ticked
                label: popup.tick
                onFlipped: on => popup.tickFlipped(on)
            }

            UiText {
                Layout.fillWidth: true
                text: popup.tick
                wrapMode: Text.WordWrap
                elide: Text.ElideNone
            }
        }

        RowLayout {
            Layout.alignment: Qt.AlignRight
            spacing: Theme.space_md

            ActionButton {
                id: noButton

                kind: popup.noKind
                text: popup.no
                onClicked: popup.answer(false)
            }

            ActionButton {
                id: yesButton

                objectName: "confirmYes"
                visible: popup.yes !== ""
                enabled: popup.ready
                kind: popup.danger ? "danger" : "primary"
                text: popup.yes
                onClicked: popup.answer(true)
            }
        }
    }
}
