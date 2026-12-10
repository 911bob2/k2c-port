// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import android.graphics.Insets;
import android.os.Build;
import android.view.DisplayCutout;
import android.view.View;
import android.view.WindowInsets;

/**
 * Keeps the port's own screens (saves, licences, the cloud check at start) clear of the status
 * bar, the navigation or gesture bar and a camera cutout. From Android 15 an app that targets it
 * (the port targets 36) is drawn edge to edge: its window reaches under those bars, and a plain
 * view tree starts at the very top of the screen. The root view gets the bars' sizes as extra
 * padding, on top of its own, each time they change (rotation, bars shown or hidden).
 */
final class SystemBars {
    private SystemBars() {
    }

    /** Pads {@code root} by the system bars and the display cutout, kept up to date. */
    static void pad(final View root) {
        final int left = root.getPaddingLeft();
        final int top = root.getPaddingTop();
        final int right = root.getPaddingRight();
        final int bottom = root.getPaddingBottom();
        root.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override
            public WindowInsets onApplyWindowInsets(View view, WindowInsets insets) {
                int[] bars = sizes(insets);
                view.setPadding(left + bars[0], top + bars[1], right + bars[2], bottom + bars[3]);
                return insets;
            }
        });
        root.requestApplyInsets();
    }

    /** Left, top, right and bottom sizes of the system bars and the cutout, in pixels. */
    static int[] sizes(WindowInsets insets) {
        if (Build.VERSION.SDK_INT >= 30) {
            Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            return new int[] {bars.left, bars.top, bars.right, bars.bottom};
        }
        @SuppressWarnings("deprecation")
        int[] bars = {insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom()};
        if (Build.VERSION.SDK_INT >= 28) {
            DisplayCutout cutout = insets.getDisplayCutout();
            if (cutout != null) {
                bars[0] = Math.max(bars[0], cutout.getSafeInsetLeft());
                bars[1] = Math.max(bars[1], cutout.getSafeInsetTop());
                bars[2] = Math.max(bars[2], cutout.getSafeInsetRight());
                bars[3] = Math.max(bars[3], cutout.getSafeInsetBottom());
            }
        }
        return bars;
    }
}
