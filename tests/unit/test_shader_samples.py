# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small Metal programs written for the shader tests, in the shape Unity's HLSLcc gives its output.

They are written for these tests (no game or Unity shader text); the other shader test modules
import them.
"""

HEADER = """#include <metal_stdlib>
#include <metal_texture>
using namespace metal;
"""

VERTEX = HEADER + """struct VGlobals_Type
{
    float4 _Tint;
    float4 hlslcc_mtx4x4unity_ObjectToWorld[4];
    float4 hlslcc_mtx4x4unity_MatrixVP[4];
    float4 _MainTex_ST;
};

struct Mtl_VertexIn
{
    float4 POSITION0 [[ attribute(0) ]] ;
    float2 TEXCOORD0 [[ attribute(1) ]] ;
    float4 COLOR0 [[ attribute(2) ]] ;
};

struct Mtl_VertexOut
{
    float4 mtl_Position [[ position, invariant ]];
    float2 TEXCOORD0 [[ user(TEXCOORD0) ]];
    float4 COLOR0 [[ user(COLOR0) ]];
    float3 TEXCOORD1 [[ user(TEXCOORD1) ]];
};

vertex Mtl_VertexOut xlatMtlMain(
    constant VGlobals_Type& VGlobals [[ buffer(0) ]],
    Mtl_VertexIn input [[ stage_in ]])
{
    Mtl_VertexOut output;
    float4 u_xlat0;
    float4 u_xlat1;
    u_xlat0 = input.POSITION0.yyyy * VGlobals.hlslcc_mtx4x4unity_ObjectToWorld[1];
    u_xlat0 = fma(VGlobals.hlslcc_mtx4x4unity_ObjectToWorld[0], input.POSITION0.xxxx, u_xlat0);
    u_xlat0 = u_xlat0 + VGlobals.hlslcc_mtx4x4unity_ObjectToWorld[3];
    u_xlat1 = u_xlat0.yyyy * VGlobals.hlslcc_mtx4x4unity_MatrixVP[1];
    output.mtl_Position = fma(VGlobals.hlslcc_mtx4x4unity_MatrixVP[0], u_xlat0.xxxx, u_xlat1);
    output.TEXCOORD0.xy = fma(input.TEXCOORD0.xy, VGlobals._MainTex_ST.xy, VGlobals._MainTex_ST.zw);
    output.COLOR0 = input.COLOR0 * VGlobals._Tint;
    output.TEXCOORD1.xyz = u_xlat0.xyz;
    return output;
}
"""

FRAGMENT = HEADER + """constant uint32_t rp_output_remap_mask [[ function_constant(1) ]];
constant const uint rp_output_remap_0 = (rp_output_remap_mask >> 0) & 0xF;
struct FGlobals_Type
{
    float _Cutoff;
    float4 _Glow;
    int _Mode;
};

struct Mtl_FragmentIn
{
    float2 TEXCOORD0 [[ user(TEXCOORD0) ]] ;
    float4 COLOR0 [[ user(COLOR0) ]] ;
};

struct Mtl_FragmentOut
{
    float4 SV_Target0 [[ color(rp_output_remap_0) ]];
};

fragment Mtl_FragmentOut xlatMtlMain(
    constant FGlobals_Type& FGlobals [[ buffer(0) ]],
    sampler sampler_MainTex [[ sampler (0) ]],
    texture2d<float, access::sample > _MainTex [[ texture(0) ]] ,
    Mtl_FragmentIn input [[ stage_in ]])
{
    Mtl_FragmentOut output;
    float4 u_xlat0;
    bool u_xlatb1;
    bool4 u_xlatb2;
    uint u_xlatu3;
    u_xlat0 = _MainTex.sample(sampler_MainTex, input.TEXCOORD0.xy);
    u_xlat0 = u_xlat0 * input.COLOR0;
    u_xlatb1 = u_xlat0.w<FGlobals._Cutoff;
    if(((int(u_xlatb1) * int(0xffffffffu)))!=0){discard_fragment();}
    u_xlatb2 = (u_xlat0<FGlobals._Glow);
    u_xlat0 = select(u_xlat0, FGlobals._Glow, bool4(u_xlatb2));
    u_xlatu3 = as_type<uint>(u_xlat0.x) & 0x7fffffu;
    u_xlat0.x = (FGlobals._Mode == 1) ? float(u_xlatu3) : saturate(u_xlat0.x);
    output.SV_Target0 = u_xlat0;
    return output;
}
"""


def fragment_with(param: str, statement: str) -> str:
    """A minimal fragment program with one extra parameter and one extra statement."""
    return HEADER + """struct Mtl_FragmentOut
{
    float4 SV_Target0 [[ color(0) ]];
};

fragment Mtl_FragmentOut xlatMtlMain(
    sampler sampler_MainTex [[ sampler (0) ]],
    """ + param + """)
{
    Mtl_FragmentOut output;
    float4 u_xlat0;
    u_xlat0 = float4(0.0, 0.0, 0.0, 0.0);
    """ + statement + """
    output.SV_Target0 = u_xlat0;
    return output;
}
"""


def vertex_with_body(lines: str, extra_globals: str = "") -> str:
    """A vertex program whose body (after the clip position is in u_xlat0) is ``lines``."""
    return HEADER + """struct VGlobals_Type
{
    float4 hlslcc_mtx4x4unity_MatrixVP[4];
    float4 _ProjectionParams;
    float4 unity_LightShadowBias;
    float4 unity_FogParams;
""" + extra_globals + """};

struct Mtl_VertexIn
{
    float4 POSITION0 [[ attribute(0) ]] ;
};

struct Mtl_VertexOut
{
    float4 mtl_Position [[ position, invariant ]];
    float TEXCOORD1 [[ user(TEXCOORD1) ]];
};

vertex Mtl_VertexOut xlatMtlMain(
    constant VGlobals_Type& VGlobals [[ buffer(0) ]],
    Mtl_VertexIn input [[ stage_in ]])
{
    Mtl_VertexOut output;
    float4 u_xlat0;
    float4 u_xlat1;
    float u_xlat2;
    u_xlat1 = input.POSITION0.yyyy * VGlobals.hlslcc_mtx4x4unity_MatrixVP[1];
    u_xlat0 = fma(VGlobals.hlslcc_mtx4x4unity_MatrixVP[0], input.POSITION0.xxxx, u_xlat1);
""" + lines + """
    return output;
}
"""


# UNITY_Z_0_FAR_FROM_CLIPSPACE as a reversed-Z (Metal) compile leaves it, feeding linear fog.
FOG_LINES = """    output.mtl_Position = u_xlat0;
    u_xlat1.x = u_xlat0.z / VGlobals._ProjectionParams.y;
    u_xlat1.x = (-u_xlat1.x) + 1.0;
    u_xlat1.x = u_xlat1.x * VGlobals._ProjectionParams.z;
    u_xlat1.x = max(u_xlat1.x, 0.0);
    output.TEXCOORD1 = fma(u_xlat1.x, VGlobals.unity_FogParams.z, VGlobals.unity_FogParams.w);"""

# UnityApplyLinearShadowBias as a reversed-Z (Metal) compile leaves it.
SHADOW_LINES = """    u_xlat1.x = VGlobals.unity_LightShadowBias.x / u_xlat0.w;
    u_xlat1.x = min(u_xlat1.x, 0.0);
    u_xlat1.x = max(u_xlat1.x, -1.0);
    u_xlat2 = u_xlat0.z + u_xlat1.x;
    u_xlat1.x = min(u_xlat0.w, u_xlat2);
    output.mtl_Position.xyw = u_xlat0.xyw;
    u_xlat0.x = (-u_xlat2) + u_xlat1.x;
    output.mtl_Position.z = fma(VGlobals.unity_LightShadowBias.y, u_xlat0.x, u_xlat2);
    output.TEXCOORD1 = 0.0;"""

FRAGMENT_FOG = HEADER + """struct Mtl_FragmentIn
{
    float TEXCOORD1 [[ user(TEXCOORD1) ]] ;
};

struct Mtl_FragmentOut
{
    float4 SV_Target0 [[ color(0) ]];
};

fragment Mtl_FragmentOut xlatMtlMain(
    Mtl_FragmentIn input [[ stage_in ]])
{
    Mtl_FragmentOut output;
    output.SV_Target0 = float4(input.TEXCOORD1);
    return output;
}
"""
