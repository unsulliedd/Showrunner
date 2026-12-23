import QtQuick
import QtQuick.Layouts
import Showrunner

// What a download or a removal is doing, above the list of programs: neutral while it goes on, with its progress and
// Cancel where it has them; then green or red with what came of it, until Done. It slides open and shut, and the list
// under it moves along.
Item {
    id: bar

    required property var programs
    readonly property bool open: programs.message !== ""
    // Kept while the bar slides shut, when there is nothing left to say.
    property string said: ""
    property string tone: "muted"

    // The height the bar has now, with the space over it: animated, so it slides.
    property real room: open ? box.height + Theme.space_md : 0

    Layout.fillWidth: true
    // Set outright: a layout takes an implicit height of 0 for none given, and would keep the last one.
    Layout.preferredHeight: room
    clip: true
    visible: room > 0

    Behavior on room {
        NumberAnimation {
            duration: Theme.slide_ms
            easing.type: Easing.OutCubic
        }
    }

    function follow() {
        if (open) {
            said = programs.message
            tone = programs.tone
        }
    }

    Component.onCompleted: follow()

    Connections {
        target: bar.programs

        function onStatus_changed() {
            bar.follow()
        }
    }

    Rectangle {
        id: box

        // On the lower edge, so it comes in from the top as the room for it opens.
        anchors.bottom: parent.bottom
        width: parent.width
        height: column.implicitHeight + 2 * Theme.space_md
        radius: Theme.radius_md
        color: bar.tone === "add" ? Theme.add_soft : bar.tone === "drop" ? Theme.drop_soft : Theme.panel_2
        border.width: Theme.stroke
        border.color: bar.tone === "add" ? Theme.add : bar.tone === "drop" ? Theme.drop : Theme.control

        ColumnLayout {
            id: column

            x: Theme.space_lg
            y: Theme.space_md
            width: parent.width - 2 * Theme.space_lg
            spacing: Theme.space_md

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.space_lg

                UiText {
                    objectName: "programsMessage"
                    Layout.fillWidth: true
                    // As tall as the button, so the bar keeps its height with and without one.
                    Layout.minimumHeight: Theme.row_md
                    text: bar.said
                    color: bar.tone === "add" ? Theme.add : bar.tone === "drop" ? Theme.drop : Theme.ink
                    wrapMode: Text.Wrap
                    elide: Text.ElideNone
                }

                // One button for both, so the keyboard stays on it when Cancel becomes Done.
                ActionButton {
                    objectName: "programsBarButton"
                    visible: bar.programs.cancellable || bar.programs.dismissable
                    text: Strings.t(bar.programs.cancellable ? "prefs.programs.cancel" : "prefs.programs.done")
                    onClicked: bar.programs.cancellable ? bar.programs.cancel() : bar.programs.dismiss()
                }
            }

            ProgressLine {
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.space_sm
                visible: bar.programs.progress >= 0
                value: bar.programs.progress
            }
        }
    }
}
