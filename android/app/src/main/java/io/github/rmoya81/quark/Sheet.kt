package io.github.rmoya81.quark

import android.app.Activity
import android.app.Dialog
import android.graphics.Typeface
import android.view.Gravity
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/**
 * A choice as a sheet from the bottom of the screen, in the app's own colours: what Android
 * apps do now, instead of a white box in the middle. Each row is one tap.
 */
object Sheet {
    class Row(val label: String, val detail: String? = null, val current: Boolean = false, val danger: Boolean = false, val action: () -> Unit)

    /** [footer]: a way out below a line, apart from the choices (say, "Settings"). */
    fun show(activity: Activity, title: String, rows: List<Row>, footer: Pair<String, () -> Unit>? = null): Dialog {
        val density = activity.resources.displayMetrics.density
        fun dp(value: Int) = (value * density).toInt()
        val dialog = Dialog(activity)
        dialog.requestWindowFeature(android.view.Window.FEATURE_NO_TITLE)
        val column = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(10), dp(12), dp(20))
            setBackgroundResource(R.drawable.sheet)
        }
        column.addView(android.view.View(activity).apply { setBackgroundResource(R.drawable.sheet_handle) },
            LinearLayout.LayoutParams(dp(36), dp(4)).apply { gravity = Gravity.CENTER_HORIZONTAL; bottomMargin = dp(10) })
        column.addView(TextView(activity).apply {
            text = title
            textSize = 18f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(activity.getColor(R.color.text))
            setPadding(dp(12), dp(4), dp(12), dp(8))
        })
        for (row in rows) {
            val item = LinearLayout(activity).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER_VERTICAL
                minimumHeight = dp(52)
                setPadding(dp(12), dp(10), dp(12), dp(10))
                setBackgroundResource(R.drawable.sheet_row)
                isClickable = true
                isFocusable = true
                setOnClickListener {
                    dialog.dismiss()
                    row.action()
                }
            }
            item.addView(TextView(activity).apply {
                text = row.label
                textSize = 16f
                if (row.current) setTypeface(typeface, Typeface.BOLD)
                setTextColor(activity.getColor(if (row.danger) R.color.danger else if (row.current) R.color.accent else R.color.text))
            })
            row.detail?.let { detail ->
                item.addView(TextView(activity).apply {
                    text = detail
                    textSize = 13f
                    setTextColor(activity.getColor(R.color.muted))
                })
            }
            column.addView(item, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        }
        footer?.let { (label, action) ->
            column.addView(android.view.View(activity).apply { setBackgroundColor(activity.getColor(R.color.border)) },
                LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1)).apply { topMargin = dp(8); bottomMargin = dp(8) })
            column.addView(TextView(activity).apply {
                text = label
                textSize = 16f
                setTextColor(activity.getColor(R.color.accent))
                gravity = Gravity.CENTER_VERTICAL
                minHeight = dp(48)
                setPadding(dp(12), 0, dp(12), 0)
                setBackgroundResource(R.drawable.sheet_row)
                isClickable = true
                isFocusable = true
                setOnClickListener {
                    dialog.dismiss()
                    action()
                }
            }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        }
        dialog.setContentView(ScrollView(activity).apply { addView(column) })
        dialog.window?.apply {
            setBackgroundDrawableResource(android.R.color.transparent)
            setGravity(Gravity.BOTTOM)
            setLayout(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            setWindowAnimations(android.R.style.Animation_InputMethod) // slides up from the bottom
            addFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND)
        }
        dialog.show()
        return dialog
    }
}
