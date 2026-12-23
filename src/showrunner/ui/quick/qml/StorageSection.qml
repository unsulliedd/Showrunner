import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// Storage: what Showrunner keeps on disk, one row per kind with its size and its Clear; the models it downloaded have
// a line and a Remove… each. Sizes are measured in the background, a pulsing bar standing in until they arrive. The
// kept results and a model ask first; the other rows clear at once and say what they freed.
SettingsPage {
    id: page

    readonly property var storage: app.settings.storage

    title: Strings.t("prefs.section.storage")
    lead: Strings.t("prefs.storage.lead")

    actions: [
        ActionButton {
            objectName: "storageOpenFolder"
            text: Strings.t("prefs.storage.open_folder")
            onClicked: page.storage.open_folder()
        }
    ]

    RowLayout {
        Layout.fillWidth: true
        spacing: Theme.space_md

        UiText {
            Layout.fillWidth: true
            text: page.storage.place
            mono: true
            color: Theme.faint
            font.pixelSize: Theme.text_sm
            elide: Text.ElideLeft
        }

        UiText {
            objectName: "storageTotal"
            text: page.storage.total
            color: Theme.faint
            font.pixelSize: Theme.text_sm
        }
    }

    Rectangle {
        objectName: "storageNotice"
        readonly property string tone: page.storage.notice.tone || ""

        Layout.fillWidth: true
        visible: tone !== ""
        implicitHeight: said.implicitHeight + 2 * Theme.space_md
        radius: Theme.radius_md
        color: tone === "add" ? Theme.add_soft : tone === "drop" ? Theme.drop_soft : Theme.change_soft
        border.width: Theme.stroke
        border.color: tone === "add" ? Theme.add : tone === "drop" ? Theme.drop : Theme.change

        UiText {
            id: said

            objectName: "storageNoticeText"
            x: Theme.space_lg
            y: Theme.space_md
            width: parent.width - 2 * Theme.space_lg
            text: page.storage.notice.text || ""
            color: parent.tone === "add" ? Theme.add : parent.tone === "drop" ? Theme.drop : Theme.change
            wrapMode: Text.Wrap
            elide: Text.ElideNone
        }
    }

    // Holds the place of a size until it is measured.
    component Pulse: Rectangle {
        implicitWidth: Theme.storage_size * 2 / 3
        implicitHeight: Theme.text_sm
        radius: Theme.radius_sm
        color: Theme.line

        SequentialAnimation on opacity {
            loops: Animation.Infinite

            NumberAnimation {
                to: 0.35
                duration: Theme.pulse_ms
            }

            NumberAnimation {
                to: 1
                duration: Theme.pulse_ms
            }
        }
    }

    // A row's button, in a column of its own width so the sizes line up. A disabled button takes no pointer, so why
    // it waits is shown from the item around it.
    component Action: Item {
        id: action

        property alias text: button.text
        property alias name: button.objectName
        property bool offered: true
        property bool active: false
        property string wait: ""

        signal clicked()

        implicitWidth: Theme.storage_action
        implicitHeight: Theme.row_md

        ActionButton {
            id: button

            anchors.right: parent.right
            visible: action.offered
            enabled: action.active
            onClicked: action.clicked()
        }

        HoverHandler {
            id: hover
        }

        Tip {
            visible: hover.hovered && action.offered && action.wait !== ""
            text: action.wait
        }
    }

    Repeater {
        model: page.storage.rows

        delegate: ColumnLayout {
            id: entry

            required property var modelData

            objectName: "storageRow_" + modelData.key
            Layout.fillWidth: true
            spacing: Theme.space_md
            Accessible.role: Accessible.Grouping
            Accessible.name: modelData.title

            Rectangle {
                Layout.fillWidth: true
                implicitHeight: Theme.stroke
                color: Theme.line
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.space_lg

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Theme.space_sm

                    UiText {
                        Layout.fillWidth: true
                        text: entry.modelData.title
                        font.weight: Font.DemiBold
                        wrapMode: Text.WordWrap
                        elide: Text.ElideNone
                    }

                    Hint {
                        text: entry.modelData.about
                    }

                    // How long an unused result is kept; it can change while a job runs.
                    RowLayout {
                        visible: entry.modelData.key === "results"
                        spacing: Theme.space_md

                        UiText {
                            text: Strings.t("prefs.storage.keep")
                            color: Theme.muted
                            font.pixelSize: Theme.text_sm
                        }

                        InputField {
                            id: days

                            objectName: "storageKeepDays"
                            Layout.preferredWidth: Theme.storage_days
                            horizontalAlignment: TextInput.AlignRight
                            label: Strings.t("prefs.storage.keep")
                            text: page.storage.keep_days
                            inputMethodHints: Qt.ImhDigitsOnly
                            validator: RegularExpressionValidator {
                                regularExpression: /[0-9]{0,5}/
                            }
                            onEditingFinished: {
                                page.storage.set_keep_days(text)
                                text = Qt.binding(() => page.storage.keep_days)
                            }

                            HoverHandler {
                                id: daysHover
                            }

                            Tip {
                                visible: daysHover.hovered
                                text: Strings.t("prefs.storage.keep.tip")
                            }
                        }

                        UiText {
                            text: Strings.t("prefs.storage.days")
                            color: Theme.muted
                            font.pixelSize: Theme.text_sm
                        }
                    }
                }

                Item {
                    Layout.alignment: Qt.AlignVCenter
                    implicitWidth: Theme.storage_size
                    implicitHeight: Theme.row_md

                    Pulse {
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        visible: entry.modelData.measuring
                    }

                    UiText {
                        objectName: "storageSize_" + entry.modelData.key
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        text: entry.modelData.size
                        color: text === Strings.t("prefs.storage.none") ? Theme.faint : Theme.ink
                    }
                }

                Action {
                    Layout.alignment: Qt.AlignVCenter
                    name: "storageClear_" + entry.modelData.key
                    text: entry.modelData.button
                    offered: entry.modelData.offered
                    active: entry.modelData.enabled
                    wait: entry.modelData.wait
                    onClicked: page.storage.clear(entry.modelData.key)
                }
            }

            Repeater {
                model: entry.modelData.models

                delegate: RowLayout {
                    id: model

                    required property var modelData

                    Layout.fillWidth: true
                    spacing: Theme.space_lg

                    UiText {
                        Layout.fillWidth: true
                        text: model.modelData.name
                    }

                    // Why Remove is held back beyond a job: the app's server, or a download.
                    Hint {
                        Layout.fillWidth: false
                        text: model.modelData.refusal
                    }

                    UiText {
                        Layout.preferredWidth: Theme.storage_size
                        horizontalAlignment: Text.AlignRight
                        text: model.modelData.size
                    }

                    Action {
                        name: "storageRemove_" + model.modelData.id
                        text: Strings.t("prefs.storage.remove")
                        active: model.modelData.enabled
                        wait: entry.modelData.wait
                        onClicked: page.storage.remove(model.modelData.id)
                    }
                }
            }
        }
    }

    Rectangle {
        Layout.fillWidth: true
        implicitHeight: Theme.stroke
        color: Theme.line
    }

    Hint {
        text: Strings.t("prefs.storage.not_listed")
    }

    ConfirmPopup {
        id: ask

        objectName: "storageQuestion"
        heading: page.storage.question.title || ""
        text: page.storage.question.text || ""
        yes: page.storage.question.yes || ""
        danger: true
        onAccepted: page.storage.answer(true)
        onRejected: page.storage.answer(false)
    }

    Connections {
        target: page.storage

        function onChanged() {
            if (page.storage.question.title !== undefined && !ask.opened)
                ask.open()
        }
    }
}
