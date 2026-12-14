#pragma once
#include <optix.h>
#include <vector_types.h>

// Shared host/device ABI. All array pointers refer to CUDA device memory.
struct Params {
    OptixTraversableHandle gas;
    const float3* origin;       // one float3, shared by all rays
    const float3* directions;   // N float3s, no normalization
    int* triangle;             // N int32s
    float3* tuv;               // N float3s: ray parameter, barycentric u, v
    unsigned int count;
    float tmin;
    float tmax;
};
