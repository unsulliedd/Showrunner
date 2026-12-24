import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// The drawer's Jobs tab: the job's progress and Cancel, then each file with its steps as the stage runs them
// (the active one with its percentage), and once a file ends what was done or why not, the remux check included.
Item {
    id: panel

    readonly property var job: app.jobs.view
    // The time column fits the longest text it shows, measured as the column draws it: an hour-long time so far, or
    // the words of a file that waits for approval.
    readonly property real timeWidth: Math.max(longestTime.implicitWidth, heldWords.implicitWidth)

    UiText {
        id: longestTime

        visible: false
        font.pixelSize: Theme.text_sm
        text: Strings.f("jobs.so_far", { time: "00:00:00" })
    }

    UiText {
        id: heldWords

        visible: false
        font.pixelSize: Theme.text_sm
        text: Strings.t("jobs.state.held")
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Theme.space_lg
        spacing: Theme.space_md

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space_lg

            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.space_sm

                Row {
                    spacing: Theme.space_md

                    UiText {
                        text: panel.job.title || ""
                        font.weight: Font.Bold
                    }

                    UiText {
                        text: panel.job.started || ""
                        color: Theme.muted
                        font.pixelSize: Theme.text_sm
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.space_lg

                    ProgressLine {
                        Layout.fillWidth: true
                        value: panel.job.fraction || 0
                        Accessible.name: panel.job.count || ""
                    }

                    UiText {
                        text: panel.job.line || ""
                        color: Theme.muted
                        font.pixelSize: Theme.text_sm
                    }
                }
            }

            ActionButton {
                objectName: "jobCancel"
                visible: panel.job.running === true
                kind: "outline"
                iconName: "x"
                text: Strings.t("jobs.cancel")
                onClicked: app.jobs.cancel()
            }

            ActionButton {
                objectName: "reviewJobSync"
                visible: (panel.job.review_sync || "") !== ""
                text: panel.job.review_sync || ""
                onClicked: app.review.sync.open_job()

                Tip {
                    visible: parent.hovered
                    text: Strings.t("jobs.review_sync_tip")
                }
            }

            ActionButton {
                visible: panel.job.running === false
                kind: "ghost"
                text: Strings.t("jobs.clear")
                onClicked: app.jobs.clear()
            }
        }

        UiText {
            Layout.fillWidth: true
            visible: (panel.job.summary || "") !== ""
            text: panel.job.summary || ""
            font.weight: Font.Medium
            wrapMode: Text.WordWrap
        }

        ListView {
            id: rows

            objectName: "jobRows"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: Theme.space_xs
            boundsBehavior: Flickable.StopAtBounds
            // A count, not the rows: the rows are rebuilt on every step and every clock tick, and a new array would
            // reset the view and make every delegate again each time.
            model: (panel.job.rows || []).length
            // It follows the running file, or the first that failed.
            readonly property int active: panel.job.active ?? -1
            onActiveChanged: if (active >= 0) positionViewAtIndex(active, ListView.Contain)

            delegate: Rectangle {
                id: row

                required property int index
                readonly property var modelData: panel.job.rows[index]

                width: rows.width
                implicitHeight: content.implicitHeight + 2 * Theme.space_md
                radius: Theme.radius_md
                color: modelData.state === "running" ? Theme.panel_2 : "transparent"
                border.width: modelData.state === "running" ? Theme.stroke : 0
                border.color: Theme.line_strong
                Accessible.role: Accessible.ListItem
                Accessible.name: modelData.file + " " + modelData.time

                FileMenu {
                    path: row.modelData.path
                    review: true
                }

                // A rule between files, so a long list stays easy to follow.
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: -rows.spacing / 2
                    height: Theme.stroke
                    visible: row.index < rows.count - 1 && row.modelData.state !== "running"
                    color: Theme.line
                }

                ColumnLayout {
                    id: content

                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: Theme.space_md
                    spacing: Theme.space_sm

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.space_lg

                        // The file name takes the room the steps leave, so a wide window widens the name, not the
                        // steps' lines.
                        RowLayout {
                            id: fileColumn

                            Layout.fillWidth: true
                            Layout.minimumWidth: Theme.matrix_label
                            Layout.preferredWidth: Theme.jobs_file
                            spacing: Theme.space_md

                            Icon {
                                // Kept in place while waiting, so every name starts at the same x.
                                opacity: row.modelData.state !== "waiting" ? 1 : 0
                                name: row.modelData.state === "done" ? "check"
                                    : row.modelData.state === "running" ? "resume" : "alert"
                                size: Theme.icon_sm
                                color: row.modelData.state === "done" ? Theme.add
                                     : row.modelData.state === "running" ? Theme.control
                                     : row.modelData.state === "failed" ? Theme.drop : Theme.change
                            }

                            UiText {
                                Layout.fillWidth: true
                                text: row.modelData.file
                                elide: Text.ElideMiddle
                                font.weight: Font.Medium

                                HoverHandler {
                                    id: fileHover
                                }

                                Tip {
                                    visible: fileHover.hovered && parent.truncated
                                    text: row.modelData.path
                                }
                            }
                        }

                        // Counts, not the arrays: a new array on every change would make each phase and line again.
                        // A count that shrinks reaches a phase that is gone before its delegate is.
                        Repeater {
                            model: row.modelData.phases.length

                            delegate: ColumnLayout {
                                required property int index
                                readonly property var modelData: row.modelData.phases[index]
                                                                 ?? ({ label: "", state: "waiting", percent: -1 })

                                Layout.preferredWidth: Theme.jobs_phase
                                spacing: Theme.space_xs

                                RowLayout {
                                    Layout.fillWidth: true

                                    UiText {
                                        Layout.fillWidth: true
                                        // The running phase is named in full beside its window or percent: the phase
                                        // widens for both, as "Translate again" and its window do not fit its width.
                                        Layout.minimumWidth: modelData.state === "active" ? implicitWidth : 0
                                        text: modelData.label
                                        color: modelData.state === "waiting" || modelData.state === "skipped"
                                               ? Theme.faint : Theme.ink
                                        font.pixelSize: Theme.text_sm
                                        font.weight: modelData.state === "waiting" ? Font.Normal : Font.DemiBold
                                    }

                                    UiText {
                                        visible: modelData.percent >= 0 || !!modelData.note
                                        // A translation says which window it asks for; the other phases their percent.
                                        text: modelData.note ? modelData.note
                                            : Strings.f("jobs.percent", { percent: modelData.percent })
                                        color: Theme.control
                                        font.pixelSize: Theme.text_sm
                                        font.weight: Font.DemiBold
                                    }

                                    Icon {
                                        visible: modelData.state === "done" || modelData.state === "failed"
                                        name: modelData.state === "done" ? "check" : "x"
                                        size: Theme.icon_sm
                                        color: modelData.state === "done" ? Theme.add : Theme.drop
                                    }
                                }

                                ProgressLine {
                                    Layout.fillWidth: true
                                    value: modelData.state === "done" || modelData.state === "failed" ? 1
                                         : modelData.state === "active" ? Math.max(modelData.percent, 0) / 100 : 0
                                    fill: modelData.state === "done" ? Theme.add
                                        : modelData.state === "failed" ? Theme.drop : Theme.control
                                }
                            }
                        }

                        UiText {
                            objectName: "jobTime"
                            Layout.minimumWidth: panel.timeWidth
                            Layout.preferredWidth: panel.timeWidth
                            horizontalAlignment: Text.AlignRight
                            text: row.modelData.time
                            color: Theme.muted
                            font.pixelSize: Theme.text_sm
                        }
                    }

                    Repeater {
                        model: row.modelData.result.length

                        delegate: UiText {
                            required property int index
                            readonly property var modelData: row.modelData.result[index] ?? ""

                            Layout.fillWidth: true
                            Layout.leftMargin: fileColumn.width + Theme.space_lg
                            text: modelData
                            color: row.modelData.state === "failed" ? Theme.drop
                                 : row.modelData.review.indexOf(modelData) >= 0 ? Theme.change : Theme.muted
                            font.pixelSize: Theme.text_sm
                            wrapMode: Text.WordWrap
                        }
                    }

                    // A file that waits for approval: Approve… opens it on the Review screen.
                    ActionButton {
                        objectName: "approveJob"
                        Layout.leftMargin: fileColumn.width + Theme.space_lg
                        visible: row.modelData.state === "held"
                        kind: "outline"
                        size: Theme.row_sm
                        text: Strings.t("jobs.approve")
                        onClicked: app.review.open(row.modelData.path, -1)

                        Tip {
                            visible: parent.hovered
                            text: Strings.t("jobs.approve_tip")
                        }
                    }

                    // A sync that needs a look: take it as it is, or open it to look.
                    Repeater {
                        model: row.modelData.looks

                        delegate: Row {
                            id: look

                            required property var modelData

                            Layout.leftMargin: fileColumn.width + Theme.space_lg
                            spacing: Theme.space_sm

                            ActionButton {
                                objectName: "acceptJobSync"
                                kind: "outline"
                                size: Theme.row_sm
                                text: Strings.t("preview.sync.accept")
                                Accessible.description: Strings.f("jobs.sync.accept", { language: look.modelData.language })
                                onClicked: app.jobs.accept_sync(look.modelData.position, look.modelData.number)

                                Tip {
                                    visible: parent.hovered
                                    text: Strings.t("preview.sync.accept_tip")
                                }
                            }

                            ActionButton {
                                objectName: "openJobSync"
                                kind: "outline"
                                size: Theme.row_sm
                                text: Strings.t("file.open")
                                Accessible.description: Strings.f("jobs.sync.open", { language: look.modelData.language })
                                onClicked: {
                                    const synced = app.jobs.sync_file(look.modelData.position, look.modelData.number)
                                    if (synced !== "")
                                        app.open_file(synced)
                                }

                                Tip {
                                    visible: parent.hovered
                                    text: Strings.t("preview.sync.open_tip")
                                }
                            }
                        }
                    }
                }
            }

            ScrollBar.vertical: Scroller {}
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space_md

            Icon {
                name: "resume"
                size: Theme.icon_sm
                color: Theme.faint
            }

            UiText {
                Layout.fillWidth: true
                text: Strings.t("jobs.safety")
                color: Theme.muted
                font.pixelSize: Theme.text_sm
                wrapMode: Text.WordWrap
            }
        }
    }
}
