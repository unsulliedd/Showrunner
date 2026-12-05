import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// Where to cut a line for Split and the moves of words: its words with a button in each gap. Escape or a click
// outside leaves the line as it is.
Popup {
    id: popup

    property string action: "split"
    property int line: -1
    property string text: ""
    // Each word, with where it ends in the text, line breaks counted, which is the cut after it.
    readonly property var words: {
        const pattern = /\S+/g
        const found = []
        for (let match = pattern.exec(text); match; match = pattern.exec(text))
            found.push({"word": match[0], "end": pattern.lastIndex})
        return found
    }

    signal picked(string action, int line, int at)

    function ask(key, index, shown) {
        action = key
        line = index
        text = shown
        open()
    }

    objectName: "wordGaps"
    anchors.centerIn: Overlay.overlay
    width: Theme.dialog_width / 2 + Theme.space_2xl * 2
    padding: Theme.space_xl
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    onOpened: if (gapWords.count > 1) gapWords.itemAt(0).button.forceActiveFocus()

    Overlay.modal: Rectangle {
        color: Theme.ground
        opacity: Theme.dim_percent / 100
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
            text: Strings.t("review.cut." + popup.action)
            color: Theme.muted
            wrapMode: Text.WordWrap
        }

        Flow {
            Layout.fillWidth: true
            spacing: Theme.space_xs

            Repeater {
                id: gapWords

                model: popup.words

                delegate: Row {
                    id: part

                    required property var modelData
                    required property int index
                    readonly property Item button: gap

                    height: Theme.row_sm
                    spacing: Theme.space_xs

                    UiText {
                        anchors.verticalCenter: parent.verticalCenter
                        text: part.modelData.word
                    }

                    AbstractButton {
                        id: gap

                        objectName: "wordGap" + part.index
                        visible: part.index < popup.words.length - 1
                        implicitWidth: Theme.space_xl
                        implicitHeight: Theme.row_sm
                        hoverEnabled: true
                        focusPolicy: Qt.StrongFocus
                        Accessible.name: Strings.f("review.cut.gap", {"word": part.modelData.word})
                        onClicked: {
                            popup.picked(popup.action, popup.line, part.modelData.end)
                            popup.close()
                        }

                        background: Rectangle {
                            radius: Theme.radius_sm
                            color: gap.hovered || gap.visualFocus ? Theme.control : "transparent"
                        }

                        contentItem: Rectangle {
                            // A thin mark in the middle of the gap.
                            implicitWidth: Theme.stroke
                            color: "transparent"

                            Rectangle {
                                anchors.centerIn: parent
                                width: Theme.stroke
                                height: parent.height
                                color: gap.hovered || gap.visualFocus ? Theme.control_ink : Theme.line_strong
                            }
                        }
                    }
                }
            }
        }

        ActionButton {
            Layout.alignment: Qt.AlignRight
            kind: "ghost"
            text: Strings.t("common.cancel")
            onClicked: popup.close()
        }
    }
}
