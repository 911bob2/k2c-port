// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId
import org.k2c.patcher.PatcherModel

/** Tests: true while nothing on screen may move (a UI dump waits for an idle screen). */
val LocalStill = compositionLocalOf { false }

/** Material's emphasized easing: quick out of the gate, soft at the end. */
private val Emphasized = CubicBezierEasing(0.2f, 0f, 0f, 1f)

@OptIn(ExperimentalComposeUiApi::class)
@Composable
fun PatcherApp(model: PatcherModel, leave: () -> Unit, bars: (dark: Boolean) -> Unit) {
    val dark = isDark(model.theme)
    LaunchedEffect(dark) { bars(dark) }           // the status bar's icons follow the app's theme, not only the system's
    PatcherTheme(model.theme, model.dynamicColour) {
        CompositionLocalProvider(LocalStill provides model.still) {
            // Test tags show up as resource ids, which is how the device tests find the buttons.
            Surface(Modifier.fillMaxSize().semantics { testTagsAsResourceId = true }) {
                val screen = model.screen
                var depth by remember { mutableIntStateOf(model.stack.size) }
                val forward = model.stack.size >= depth
                depth = model.stack.size
                // Back goes one screen back, everywhere; from Home it leaves the app. A build or a
                // download goes on in the service either way, and Home shows it.
                BackHandler(enabled = true) { if (!model.back()) leave() }
                AnimatedContent(
                    targetState = screen,
                    transitionSpec = {
                        if (model.still) {
                            fadeIn(tween(0)) togetherWith fadeOut(tween(0))
                        } else {
                            val sign = if (forward) 1 else -1
                            (slideInHorizontally(tween(300, easing = Emphasized)) { it / 8 * sign } + fadeIn(tween(220, 60))) togetherWith
                                (slideOutHorizontally(tween(220, easing = Emphasized)) { -it / 12 * sign } + fadeOut(tween(120)))
                        }
                    },
                    label = "screen",
                ) { shown ->
                    when (shown) {
                        PatcherModel.TARGET -> TargetScreen(model)
                        PatcherModel.SIGNIN -> SignInScreen(model)
                        PatcherModel.MANUAL -> ManualScreen(model)
                        PatcherModel.DOWNLOAD -> DownloadScreen(model)
                        PatcherModel.SERVER -> ServerScreen(model)
                        PatcherModel.BUILD -> BuildScreen(model)
                        PatcherModel.DETAILS -> DetailsScreen(model)
                        PatcherModel.RESULT -> ResultScreen(model)
                        PatcherModel.ADVANCED -> AdvancedScreen(model)
                        PatcherModel.STORAGE -> StorageScreen(model)
                        PatcherModel.ABOUT -> AboutScreen(model)
                        else -> HomeScreen(model)
                    }
                }
            }
        }
    }
}
