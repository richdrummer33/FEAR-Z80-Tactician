#include <optix.h>
#include <optix_device.h>
#include <cuda_runtime.h>
#include <math_constants.h>
#include "params.h"

extern "C" { __constant__ Params params; }

extern "C" __global__ void __raygen__trace() {
    const uint3 index = optixGetLaunchIndex();
    const uint3 dim = optixGetLaunchDimensions();
    const unsigned int i = index.x + dim.x * index.y;
    if (i >= params.count) return;

    unsigned int tri = 0xffffffffu;
    unsigned int t = __float_as_uint(CUDART_INF_F), u = 0, v = 0;
    optixTrace(params.gas, params.origin[0], params.directions[i],
               params.tmin, params.tmax, 0.0f, OptixVisibilityMask(255),
               OPTIX_RAY_FLAG_DISABLE_ANYHIT, 0, 1, 0, tri, t, u, v);
    params.triangle[i] = static_cast<int>(tri);
    params.tuv[i] = make_float3(__uint_as_float(t), __uint_as_float(u), __uint_as_float(v));
}

extern "C" __global__ void __closesthit__triangle() {
    const float2 uv = optixGetTriangleBarycentrics();
    optixSetPayload_0(optixGetPrimitiveIndex());
    optixSetPayload_1(__float_as_uint(optixGetRayTmax()));
    optixSetPayload_2(__float_as_uint(uv.x));
    optixSetPayload_3(__float_as_uint(uv.y));
}

extern "C" __global__ void __miss__empty() {}
