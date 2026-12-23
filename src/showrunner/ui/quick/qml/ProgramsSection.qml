import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// Programs: every external program with its state, version and place, what it turns on, and the ways to locate,
// download or look it up. A download is confirmed first; an installer starts only after a second yes. Remove… moves
// the app's own folder of a program to the Recycle Bin, after a question; a copy found elsewhere says where it came
// from instead.
SettingsPage {
    id: page

    readonly property var programs: app.settings.programs

    pinned: [
        SettingsTitle {
            title: Strings.t("prefs.programs.title")
            lead: Strings.t("prefs.programs.lead")

            actions: [
                ActionButton {
                    objectName: "recheck"
                    kind: "ghost"
                    iconName: "resume"
                    text: Strings.t("prefs.programs.recheck")
                    enabled: !page.programs.busy
                    onClicked: page.programs.check_all()
                }
            ]
        },
        ProgramsBar {
            programs: page.programs
        }
    ]

    // The programs by what they serve: each group a heading with how many are found, over its cards, two to a line.
    Repeater {
        model: page.programs.groups

        delegate: ColumnLayout {
            id: group

            required property var modelData

            Layout.fillWidth: true
            Layout.topMargin: Theme.space_md
            spacing: Theme.space_md
            Accessible.role: Accessible.Grouping
            Accessible.name: modelData.name

            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.space_xs

                RowLayout {
                    Layout.fillWidth: true

                    UiText {
                        Layout.fillWidth: true
                        text: group.modelData.name
                        font.weight: Font.DemiBold
                        Accessible.role: Accessible.Heading
                    }

                    UiText {
                        text: group.modelData.found
                        color: Theme.faint
                        font.pixelSize: Theme.text_sm
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: Theme.stroke
                    color: Theme.line
                }
            }

            GridLayout {
                id: grid

                Layout.fillWidth: true
                columns: 2
                columnSpacing: Theme.space_md
                rowSpacing: Theme.space_md

                Repeater {
                    model: group.modelData.rows

                    delegate: Rectangle {
                        id: card

                        required property var modelData

                        // Two cards to a line, as wide as each other: both fill from the same preferred width. The
                        // taller one sets the line's height.
                        Layout.fillWidth: true
                        Layout.preferredWidth: Theme.stroke
                        Layout.fillHeight: true
                        implicitHeight: body.implicitHeight + 2 * Theme.space_lg
                        radius: Theme.radius_md
                        color: Theme.panel_2
                        border.width: Theme.stroke
                        border.color: modelData.pending ? Theme.change
                                    : modelData.id === page.programs.focus ? Theme.control : Theme.line
                        Accessible.role: Accessible.Grouping
                        Accessible.name: modelData.name

                        ColumnLayout {
                            id: body

                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: parent.top
                            anchors.margins: Theme.space_lg
                            spacing: Theme.space_sm

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Theme.space_md

                                UiText {
                                    Layout.fillWidth: true
                                    text: card.modelData.name
                                    font.weight: Font.DemiBold
                                }

                                Rectangle {
                                    width: Theme.dot
                                    height: Theme.dot
                                    radius: Theme.dot / 2
                                    color: card.modelData.tone === "add" ? Theme.add
                                         : card.modelData.tone === "change" ? Theme.change
                                         : card.modelData.tone === "drop" ? Theme.drop : Theme.faint
                                }

                                UiText {
                                    text: card.modelData.state
                                    color: Theme.muted
                                }
                            }

                            Repeater {
                                model: card.modelData.details

                                delegate: UiText {
                                    required property string modelData
                                    required property int index

                                    Layout.fillWidth: true
                                    text: modelData
                                    mono: index > 0
                                    color: Theme.muted
                                    font.pixelSize: Theme.text_sm
                                }
                            }

                            // Why a bundle does not run, or what a delete left behind.
                            Hint {
                                text: card.modelData.problem
                                tone: "drop"
                            }

                            // While the program is checked, its version and place lines are held by pulsing bars, so the card
                            // keeps its height when they arrive.
                            Repeater {
                                model: card.modelData.pulses

                                delegate: UiText {
                                    required property int index

                                    // Empty, it still takes one line's height.
                                    Layout.fillWidth: true
                                    mono: index > 0
                                    font.pixelSize: Theme.text_sm

                                    Rectangle {
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: parent.width * (parent.index === 0 ? 0.25 : 0.55)
                                        height: parent.font.pixelSize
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
                                }
                            }

                            // Where a copy found elsewhere came from, or why a removal waits, in place of what it
                            // turns on.
                            Hint {
                                text: card.modelData.where || card.modelData.unlocks
                            }

                            Flow {
                                Layout.fillWidth: true
                                Layout.topMargin: Theme.space_xs
                                spacing: Theme.space_sm

                                ActionButton {
                                    visible: card.modelData.locatable
                                    text: Strings.t("dependencies.locate")
                                    enabled: !page.programs.busy
                                    onClicked: page.programs.locate(card.modelData.id)
                                }

                                ActionButton {
                                    visible: card.modelData.user_path
                                    text: Strings.t("dependencies.forget")
                                    enabled: !page.programs.busy
                                    onClicked: page.programs.forget(card.modelData.id)
                                }

                                ActionButton {
                                    objectName: "download_" + card.modelData.id
                                    visible: card.modelData.downloadable
                                    kind: card.modelData.download_kind
                                    text: card.modelData.download
                                    iconName: card.modelData.variants.length > 0 ? "down" : ""
                                    enabled: !page.programs.busy
                                    onClicked: card.modelData.variants.length > 0 ? variants.open()
                                                                                   : page.programs.download(card.modelData.id, "")

                                    Menu {
                                        id: variants

                                        y: parent.height + Theme.space_xs
                                        padding: Theme.space_sm

                                        background: Rectangle {
                                            implicitWidth: Theme.menu_width * 1.5
                                            radius: Theme.radius_md
                                            color: Theme.panel_2
                                            border.width: Theme.stroke
                                            border.color: Theme.line_strong
                                        }

                                        Instantiator {
                                            model: card.modelData.variants

                                            delegate: MenuRow {
                                                required property var modelData

                                                implicitWidth: Theme.menu_width * 1.5
                                                text: modelData.label
                                                onTriggered: page.programs.download(card.modelData.id, modelData.id)
                                            }

                                            onObjectAdded: (index, object) => variants.insertItem(index, object)
                                            onObjectRemoved: (index, object) => variants.removeItem(object)
                                        }
                                    }
                                }

                                ActionButton {
                                    objectName: "keep_" + card.modelData.id
                                    visible: card.modelData.pending
                                    text: Strings.t("dependencies.keep")
                                    enabled: !page.programs.busy
                                    onClicked: page.programs.keep(card.modelData.id)
                                }

                                ActionButton {
                                    visible: card.modelData.installed_apps
                                    text: Strings.t("dependencies.installed_apps")
                                    onClicked: page.programs.open_installed_apps()
                                }

                                // A disabled button takes no pointer, so the reason a job holds it back is shown from
                                // the item around it.
                                Item {
                                    visible: card.modelData.removable
                                    implicitWidth: removeButton.implicitWidth
                                    implicitHeight: removeButton.implicitHeight

                                    ActionButton {
                                        id: removeButton

                                        objectName: "remove_" + card.modelData.id
                                        anchors.fill: parent
                                        kind: "danger"
                                        text: card.modelData.remove
                                        enabled: card.modelData.remove_enabled && !page.programs.busy
                                        onClicked: page.programs.remove(card.modelData.id)
                                    }

                                    HoverHandler {
                                        id: removeHover
                                    }

                                    Tip {
                                        visible: removeHover.hovered && card.modelData.remove_wait !== ""
                                        text: card.modelData.remove_wait
                                    }
                                }

                                // Why Remove is held back, beside it: the app's llama.cpp server runs.
                                Rectangle {
                                    objectName: "removeRefusal_" + card.modelData.id
                                    visible: card.modelData.remove_refusal !== ""
                                    implicitWidth: refusal.implicitWidth + 2 * Theme.space_md
                                    implicitHeight: removeButton.implicitHeight
                                    radius: Theme.radius_md
                                    color: Theme.panel_2
                                    border.width: Theme.stroke
                                    border.color: Theme.line_strong

                                    UiText {
                                        id: refusal

                                        anchors.centerIn: parent
                                        text: card.modelData.remove_refusal
                                        color: Theme.muted
                                        font.pixelSize: Theme.text_sm
                                    }
                                }

                                ActionButton {
                                    kind: "ghost"
                                    iconName: "link"
                                    text: Strings.t("dependencies.official_page")
                                    onClicked: page.programs.open_page(card.modelData.id)
                                }
                            }
                        }
                    }
                }

                // Holds the second half of a last line with one card, so that card keeps the width of the others.
                Item {
                    visible: group.modelData.rows.length % 2 === 1
                    Layout.fillWidth: true
                    Layout.preferredWidth: Theme.stroke
                }
            }
        }
    }

    ConfirmPopup {
        id: ask

        objectName: "programQuestion"
        heading: page.programs.question.title || ""
        text: page.programs.question.text || ""
        yes: page.programs.question.yes_text || Strings.t("prefs.programs.yes")
        no: page.programs.question.yes_text ? Strings.t("common.cancel") : Strings.t("prefs.programs.no")
        danger: page.programs.question.danger ?? false
        // llama.cpp's question also offers its model.
        tick: page.programs.question.tick || ""
        ticked: page.programs.question.ticked ?? false
        onTickFlipped: on => page.programs.set_tick(on)
        onAccepted: page.programs.answer(true)
        onRejected: page.programs.answer(false)
    }

    function askIfWaiting() {
        if (page.visible && page.programs.question.title !== undefined && !ask.opened)
            ask.open()
    }

    // A question that came while another section showed, or after Settings was closed, is asked once Programs shows
    // again.
    Component.onCompleted: askIfWaiting()

    Connections {
        target: page.programs

        function onChanged() {
            page.askIfWaiting()
        }
    }
}
