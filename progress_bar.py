import traceback
from abc import abstractmethod

import blf
import bpy
import gpu
from gpu_extras.batch import batch_for_shader


def _draw_rect(shader, x, y, width, height, colour):
    corners = ((x, y), (x + width, y), (x + width, y + height), (x, y + height))
    batch = batch_for_shader(
        shader, "TRIS", {"pos": corners}, indices=((0, 1, 2), (0, 2, 3))
    )
    shader.uniform_float("color", colour)
    batch.draw(shader)


def draw_progress_overlay(op):
    """Draw a running ProgressOperator's progress as a box at the bottom of the 3D
    viewport, so it is visible wherever the sidebar is scrolled."""
    context = bpy.context
    region = context.region
    if region is None:
        return
    factor, label = op._progress

    scale = context.preferences.system.ui_scale
    font = 0
    text_size = 13 * scale
    pad = 10 * scale
    percent_width = 40 * scale
    blf.size(font, text_size)
    label_width = blf.dimensions(font, label)[0]

    width = max(320 * scale, label_width + 2 * pad)
    height = 56 * scale
    x = (region.width - width) / 2
    y = 40 * scale
    bar_width = width - 2 * pad - percent_width
    bar_height = 8 * scale
    accent = tuple(context.preferences.themes[0].user_interface.wcol_progress.item)

    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    gpu.state.blend_set("ALPHA")
    _draw_rect(shader, x, y, width, height, (0.1, 0.1, 0.1, 0.85))
    _draw_rect(shader, x + pad, y + pad, bar_width, bar_height, (0.3, 0.3, 0.3, 1.0))
    _draw_rect(shader, x + pad, y + pad, bar_width * factor, bar_height, accent)
    gpu.state.blend_set("NONE")

    blf.color(font, 1.0, 1.0, 1.0, 1.0)
    blf.position(font, x + pad, y + height - pad - text_size, 0)
    blf.draw(font, label)
    blf.position(font, x + width - pad - percent_width + 6 * scale, y + pad, 0)
    blf.draw(font, f"{factor:.0%}")


class ProgressBarMixin:
    """
    Mixin to add progress bar to operators: class SPRUE_OT_X(ProgressBarMixin, bpy.types.Operator).

    To use, write steps() instead of execute(). When you want to update the progress bar,
    yield the progress factor [0.0, 1.0]

    Return a status set from steps() as from execute(), None == {'FINISHED'}.
    """

    @abstractmethod
    def steps(self, context: bpy.types.Context) -> tuple[int | float, str]:
        """
        Operators override this method with their execution logic,
        yielding to update the progress bar.

        Yields:
            progress: Current progress value (`0.0` to `1.0`).
            label: Status text to display in the progress bar.
        """

    def execute(self, context):
        # Allows for "redo" of the operator
        steps = self.steps(context)
        try:
            while True:
                next(steps)
        except StopIteration as done:
            return done.value or {"FINISHED"}

    def invoke(self, context, event):
        if context.window is None:
            return self.execute(context)

        self._steps = self.steps(context)
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.01, window=context.window)
        wm.modal_handler_add(self)
        context.window.cursor_modal_set("WAIT")
        self._overlay = bpy.types.SpaceView3D.draw_handler_add(
            draw_progress_overlay, (self,), "WINDOW", "POST_PIXEL"
        )
        self._set_progress(context, 0.0, self.bl_label)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        # Swallow all input until done, so nothing can be undone/deleted between ticks
        if event.type != "TIMER":
            return {"RUNNING_MODAL"}

        try:
            factor, label = next(self._steps)
        except StopIteration as done:
            self._finish(context)
            return done.value or {"FINISHED"}
        except Exception as e:
            self._finish(context)
            traceback.print_exc()
            self.report({"ERROR"}, f"{type(e).__name__}: {e!s}")
            return {"CANCELLED"}

        self._set_progress(context, factor, label)
        return {"RUNNING_MODAL"}

    def cancel(self, context):
        self._finish(context)

    def _set_progress(self, context, factor, label):
        """Show progress in the viewport overlay and the status bar."""
        self._progress = (factor, label)
        context.workspace.status_text_set(label or None)
        for area in context.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()

    def _finish(self, context):
        # Remove the overlay before Blender frees this operator
        context.window_manager.event_timer_remove(self._timer)
        context.window.cursor_modal_restore()
        bpy.types.SpaceView3D.draw_handler_remove(self._overlay, "WINDOW")
        self._set_progress(context, 0.0, "")
