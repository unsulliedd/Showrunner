import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// The Lines panel of the Subtitles place: the selected file's subtitle, one cue per row, with what the chosen cleanup
// does to it marked live. A dropped cue is struck, a changed one shows its new text under the old, each with the
// rule that did it. `app.lines` holds all of it; this only draws.
Item {
    id: panel

    readonly property var view: app.lines
    readonly property var rows: view.rows ?? []
    readonly property var languages: view.languages ?? []
    readonly property var quality: view.quality ?? []

    objectName: "linesPanel"

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Theme.space_lg
        spacing: Theme.space_md

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space_md

            UiText {
                Layout.fillWidth: true
                text: panel.view.file ?? ""
                mono: true
                elide: Text.ElideMiddle
            }

            ActionButton {
                objectName: "linesOpenReview"
                visible: (panel.view.path ?? "") !== ""
                kind: "ghost"
                size: Theme.row_sm
                text: Strings.t("review.open")
                onClicked: app.review.open(panel.view.path, -1)
            }
        }

        // Which of the file's subtitles, when it has several.
        Flow {
            Layout.fillWidth: true
            visible: panel.languages.length > 1
            spacing: Theme.space_sm

            Repeater {
                model: panel.languages

                delegate: ActionButton {
                    required property int index
                    required property var modelData

                    kind: modelData.current ? "outline" : "ghost"
                    size: Theme.row_sm
                    text: modelData.label
                    onClicked: app.pick_lines_file(index)
                }
            }
        }

        // What the last run's checks found in the file's finished subtitles.
        ColumnLayout {
            objectName: "linesQuality"
            Layout.fillWidth: true
            visible: panel.quality.length > 0
            spacing: Theme.space_xs

            UiText {
                text: Strings.t("lines.quality")
                font.pixelSize: Theme.text_sm
                font.weight: Font.DemiBold
            }

            Repeater {
                model: panel.quality

                delegate: UiText {
                    required property var modelData

                    Layout.fillWidth: true
                    text: modelData.text
                    color: modelData.look ? Theme.change : Theme.muted
                    font.pixelSize: Theme.text_sm
                    wrapMode: Text.WordWrap
                }
            }
        }

        UiText {
            objectName: "linesSummary"
            Layout.fillWidth: true
            visible: (panel.view.summary ?? "") !== ""
            text: panel.view.summary ?? ""
            color: Theme.muted
            font.pixelSize: Theme.text_sm
            wrapMode: Text.WordWrap
        }

        UiText {
            objectName: "linesSets"
            Layout.fillWidth: true
            visible: (panel.view.sets ?? "") !== ""
            text: panel.view.sets ?? ""
            color: Theme.faint
            font.pixelSize: Theme.text_xs
            wrapMode: Text.WordWrap
        }

        UiText {
            objectName: "linesEmpty"
            Layout.fillWidth: true
            visible: (panel.view.empty ?? "") !== ""
            text: panel.view.empty ?? ""
            color: Theme.muted
            wrapMode: Text.WordWrap
        }

        // Once the subtitle is made: its finished lines, with the Review screen's row, keys and actions.
        LineList {
            objectName: "linesFinished"
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: panel.view.finished ?? false
            rows: visible ? panel.rows : []
            actions: app.lines_actions
            // The panel is too narrow for six columns: when it starts, what it says, and how it reads.
            shown: ["start", "finished", "quality"]
        }

        ListView {
            id: list

            objectName: "linesList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: panel.rows.length > 0 && !(panel.view.finished ?? false)
            clip: true
            model: visible ? panel.rows : []
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: Scroller {}

            delegate: Item {
                id: line

                required property var modelData

                width: list.width - Theme.space_lg
                implicitHeight: cue.implicitHeight + 2 * Theme.space_sm
                height: implicitHeight

                Rectangle {
                    anchors.bottom: parent.bottom
                    width: parent.width
                    height: Theme.stroke
                    color: Theme.line
                }

                RowLayout {
                    id: cue

                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Theme.space_md

                    UiText {
                        Layout.preferredWidth: Theme.cue_time_width
                        Layout.alignment: Qt.AlignTop
                        text: line.modelData.time
                        color: Theme.faint
                        mono: true
                        font.pixelSize: Theme.text_xs
                    }

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0

                        UiText {
                            Layout.fillWidth: true
                            text: line.modelData.text
                            color: line.modelData.state === "dropped" ? Theme.drop : line.modelData.state === "kept" ? Theme.ink : Theme.muted
                            font.pixelSize: Theme.text_sm
                            font.strikeout: line.modelData.state === "dropped"
                            wrapMode: Text.WordWrap
                        }

                        UiText {
                            Layout.fillWidth: true
                            visible: line.modelData.after !== ""
                            text: line.modelData.after
                            color: Theme.change
                            font.pixelSize: Theme.text_sm
                            wrapMode: Text.WordWrap
                        }

                        UiText {
                            Layout.fillWidth: true
                            visible: line.modelData.rule !== ""
                            text: line.modelData.state === "looped" ? Strings.t("lines.looped") : line.modelData.rule
                            color: Theme.faint
                            font.pixelSize: Theme.text_xs
                            elide: Text.ElideRight
                        }
                    }

                    // Accept and decline, as on the Review screen: a declined change keeps the line at the next Apply.
                    IconButton {
                        objectName: "linesAccept"
                        Layout.alignment: Qt.AlignTop
                        visible: (panel.view.can_decline ?? false) && (line.modelData.state === "dropped" || line.modelData.state === "changed")
                        iconName: "check"
                        active: !line.modelData.declined
                        label: Strings.t("review.accept")
                        tip: Strings.t("review.accept_tip")
                        onClicked: app.decline_line(line.modelData.rule_key, line.modelData.before, false)
                    }

                    IconButton {
                        objectName: "linesDecline"
                        Layout.alignment: Qt.AlignTop
                        visible: (panel.view.can_decline ?? false) && (line.modelData.state === "dropped" || line.modelData.state === "changed")
                        iconName: "x"
                        active: line.modelData.declined
                        label: Strings.t("review.decline")
                        tip: Strings.t("review.decline_tip")
                        onClicked: app.decline_line(line.modelData.rule_key, line.modelData.before, true)
                    }
                }
            }
        }

        UiText {
            Layout.fillWidth: true
            visible: (panel.view.more ?? 0) > 0
            text: Strings.f("lines.more", {"count": panel.view.more ?? 0})
            color: Theme.faint
            font.pixelSize: Theme.text_xs
        }
    }
}
