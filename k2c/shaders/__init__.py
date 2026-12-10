# SPDX-License-Identifier: AGPL-3.0-or-later
"""OpenGL ES 3 programs for a desktop player's Metal-only Shader objects.

* :mod:`.blob`: the compressed program blob of a Shader object (read and write).
* :mod:`.msl` / :mod:`.glsl`: Metal Shading Language as Unity's HLSLcc writes it, parsed and
  translated to GLSL ES 3.00 in the form Unity's own GLES3 programs take.
* :mod:`.glparams`: the parameter entries Unity derives from a GL program's text.
* :mod:`.conventions`: Metal (reversed Z, top-left UV) conventions baked into programs.
* :mod:`.convert`: Shader objects, serialized files and whole data folders.
* :mod:`.defines`: the GraphicsSettings built-in shader define sets.
* :mod:`.validate`: compiling the results with Khronos' glslangValidator.

See docs/port/shaders.md.
"""
from .convert import (WEBGL_OUTPUTS, Report, ShaderConversionError, ShaderResult, convert_data, convert_file,
                      convert_shader, is_gl_program)
from .defines import gles3_defines
from .glsl import LinkError, TranslationError
from .msl import MslError

__all__ = ["Report", "ShaderConversionError", "ShaderResult", "convert_data", "convert_file", "convert_shader",
           "is_gl_program", "gles3_defines", "LinkError", "TranslationError", "MslError", "WEBGL_OUTPUTS"]
