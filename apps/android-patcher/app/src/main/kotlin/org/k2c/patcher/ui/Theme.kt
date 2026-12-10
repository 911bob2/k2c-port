// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher.ui

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

// The patcher's own colours, used where the device offers none of its own (before Android 12, or
// with dynamic colour switched off): the night purple and the crown gold of its icon. Every role
// is set, so that cards, bars and sheets of one screen share one family of tones.

private val OwnLight = lightColorScheme(
    primary = Color(0xFF5B4A8A),
    onPrimary = Color.White,
    primaryContainer = Color(0xFFE7DEFF),
    onPrimaryContainer = Color(0xFF1B0F3D),
    inversePrimary = Color(0xFFCBBEFF),
    secondary = Color(0xFF6E5C10),
    onSecondary = Color.White,
    secondaryContainer = Color(0xFFFBE08A),
    onSecondaryContainer = Color(0xFF231B00),
    tertiary = Color(0xFF2F6A4F),
    onTertiary = Color.White,
    tertiaryContainer = Color(0xFFB2F0CF),
    onTertiaryContainer = Color(0xFF002114),
    background = Color(0xFFFCF8FF),
    onBackground = Color(0xFF1C1B20),
    surface = Color(0xFFFCF8FF),
    onSurface = Color(0xFF1C1B20),
    surfaceVariant = Color(0xFFE6E0EC),
    onSurfaceVariant = Color(0xFF48454E),
    surfaceTint = Color(0xFF5B4A8A),
    inverseSurface = Color(0xFF313036),
    inverseOnSurface = Color(0xFFF3EFF7),
    error = Color(0xFFBA1A1A),
    onError = Color.White,
    errorContainer = Color(0xFFFFDAD6),
    onErrorContainer = Color(0xFF93000A),
    outline = Color(0xFF79757F),
    outlineVariant = Color(0xFFC9C4D0),
    scrim = Color.Black,
    surfaceBright = Color(0xFFFCF8FF),
    surfaceDim = Color(0xFFDDD8E0),
    surfaceContainerLowest = Color.White,
    surfaceContainerLow = Color(0xFFF6F2FA),
    surfaceContainer = Color(0xFFF1ECF4),
    surfaceContainerHigh = Color(0xFFEBE6EE),
    surfaceContainerHighest = Color(0xFFE5E1E9),
)

private val OwnDark = darkColorScheme(
    primary = Color(0xFFCBBEFF),
    onPrimary = Color(0xFF2D1D58),
    primaryContainer = Color(0xFF433370),
    onPrimaryContainer = Color(0xFFE7DEFF),
    inversePrimary = Color(0xFF5B4A8A),
    secondary = Color(0xFFE3C46F),
    onSecondary = Color(0xFF3B2F00),
    secondaryContainer = Color(0xFF544500),
    onSecondaryContainer = Color(0xFFFBE08A),
    tertiary = Color(0xFF96D4B4),
    onTertiary = Color(0xFF003825),
    tertiaryContainer = Color(0xFF145139),
    onTertiaryContainer = Color(0xFFB2F0CF),
    background = Color(0xFF141218),
    onBackground = Color(0xFFE6E1E9),
    surface = Color(0xFF141218),
    onSurface = Color(0xFFE6E1E9),
    surfaceVariant = Color(0xFF48454E),
    onSurfaceVariant = Color(0xFFCAC4D0),
    surfaceTint = Color(0xFFCBBEFF),
    inverseSurface = Color(0xFFE6E1E9),
    inverseOnSurface = Color(0xFF313036),
    error = Color(0xFFFFB4AB),
    onError = Color(0xFF690005),
    errorContainer = Color(0xFF93000A),
    onErrorContainer = Color(0xFFFFDAD6),
    outline = Color(0xFF938F99),
    outlineVariant = Color(0xFF48454E),
    scrim = Color.Black,
    surfaceBright = Color(0xFF3A383E),
    surfaceDim = Color(0xFF141218),
    surfaceContainerLowest = Color(0xFF0F0D13),
    surfaceContainerLow = Color(0xFF1C1B20),
    surfaceContainer = Color(0xFF201F24),
    surfaceContainerHigh = Color(0xFF2B292F),
    surfaceContainerHighest = Color(0xFF36343A),
)

/** Dark with true black behind everything: for screens that switch black pixels off. */
private fun ColorScheme.black(): ColorScheme = copy(
    background = Color.Black,
    surface = Color.Black,
    surfaceDim = Color.Black,
    surfaceContainerLowest = Color.Black,
    surfaceContainerLow = Color(0xFF0B0A0D),
    surfaceContainer = Color(0xFF121016),
    surfaceContainerHigh = Color(0xFF1A171F),
    surfaceContainerHighest = Color(0xFF242129),
)

/**
 * The one colour Material 3 has no role for: a warning that is not an error (a copy that did not
 * pass the check, a server that needs a key, a phone with little memory). Amber in both themes,
 * independent of the dynamic colours so that it always reads as a warning.
 */
@Immutable
data class Signals(val warning: Color, val onWarning: Color, val warningContainer: Color, val onWarningContainer: Color)

private val LightSignals = Signals(Color(0xFF7A5900), Color.White, Color(0xFFFFE08F), Color(0xFF261A00))
private val DarkSignals = Signals(Color(0xFFF2C14E), Color(0xFF402D00), Color(0xFF4E3B00), Color(0xFFFFE08F))

val LocalSignals = staticCompositionLocalOf { LightSignals }

/** Material 3's type scale, a little firmer in the titles and calmer in the body. */
private val PatcherType = Typography().let { base ->
    base.copy(
        headlineSmall = base.headlineSmall.copy(fontWeight = FontWeight.SemiBold),
        titleLarge = base.titleLarge.copy(fontWeight = FontWeight.Medium),
        titleMedium = base.titleMedium.copy(fontWeight = FontWeight.SemiBold),
        titleSmall = base.titleSmall.copy(fontWeight = FontWeight.SemiBold),
        bodyLarge = base.bodyLarge.copy(letterSpacing = 0.15.sp),
        labelLarge = base.labelLarge.copy(fontWeight = FontWeight.SemiBold),
    )
}

private val PatcherShapes = Shapes(
    extraSmall = RoundedCornerShape(6.dp),
    small = RoundedCornerShape(10.dp),
    medium = RoundedCornerShape(16.dp),
    large = RoundedCornerShape(22.dp),
    extraLarge = RoundedCornerShape(28.dp),
)

/**
 * Material 3, with the device's own accent colours where Android has them (12 and later).
 * [theme]: "system", "light", "dark" or "black".
 */
@Composable
fun PatcherTheme(theme: String, dynamic: Boolean, content: @Composable () -> Unit) {
    val dark = isDark(theme)
    val context = LocalContext.current
    var scheme = when {
        dynamic && Build.VERSION.SDK_INT >= 31 -> if (dark) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
        dark -> OwnDark
        else -> OwnLight
    }
    if (theme == "black") scheme = scheme.black()
    CompositionLocalProvider(LocalSignals provides if (dark) DarkSignals else LightSignals) {
        MaterialTheme(colorScheme = scheme, typography = PatcherType, shapes = PatcherShapes, content = content)
    }
}

/** Whether the scheme in use is a dark one (for the system bars' icons). */
@Composable
fun isDark(theme: String): Boolean = when (theme) {
    "light" -> false
    "dark", "black" -> true
    else -> isSystemInDarkTheme()
}
