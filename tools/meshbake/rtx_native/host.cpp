#ifdef _MSC_VER
#pragma comment(lib, "Advapi32.lib")
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <ATen/ATen.h>
#include <torch/csrc/utils/pybind.h>
#include <pybind11/pybind11.h>
#include <c10/cuda/CUDAGuard.h>
#include <c10/cuda/CUDAStream.h>
#include <c10/cuda/CUDACachingAllocator.h>
#include <cuda.h>
#include <cuda_runtime_api.h>
#include <optix.h>
#include <optix_function_table_definition.h>
#include <optix_stubs.h>
#include <optix_stack_size.h>
#include "params.h"
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <stdexcept>
#include <string>
#include <tuple>

#if OPTIX_VERSION < 80000
#error This smoke test requires OptiX SDK 8.0 or newer.
#endif

namespace py = pybind11;
static void cuda_check(cudaError_t r, const char* op) {
    if (r != cudaSuccess) throw std::runtime_error(std::string(op)+": "+cudaGetErrorString(r));
}
static void optix_check(OptixResult r, const char* op, const char* log = "") {
    if (r != OPTIX_SUCCESS) throw std::runtime_error(std::string(op)+": "+optixGetErrorName(r)+"\n"+log);
}
#define CUDA(call) cuda_check((call), #call)
#define OPTIX(call) optix_check((call), #call)
static CUdeviceptr ptr(const at::Tensor& x) { return reinterpret_cast<CUdeviceptr>(x.data_ptr()); }
struct alignas(OPTIX_SBT_RECORD_ALIGNMENT) Record { char header[OPTIX_SBT_RECORD_HEADER_SIZE]; };
static_assert(sizeof(float3)==12, "Unexpected float3 ABI");

class Scene {
    at::Tensor vertices_, gas_, sbt_records_;
    OptixDeviceContext ctx_ = nullptr;
    OptixModule module_ = nullptr;
    OptixProgramGroup rg_ = nullptr, miss_ = nullptr, hit_ = nullptr;
    OptixPipeline pipeline_ = nullptr;
    OptixTraversableHandle handle_ = 0;
    OptixShaderBindingTable sbt_ = {};
    cudaEvent_t previous_ = nullptr;
    bool launched_ = false;
    int device_;
    at::Tensor bytes(size_t n) const {
        return at::empty({static_cast<int64_t>(n)}, vertices_.options().dtype(at::kByte));
    }
    void cleanup() noexcept {
        try {
            c10::cuda::CUDAGuard guard(device_);
            if (ctx_) (void)cudaDeviceSynchronize(); // lifetime boundary only
            if (previous_) (void)cudaEventDestroy(previous_);
            if (pipeline_) (void)optixPipelineDestroy(pipeline_);
            if (hit_) (void)optixProgramGroupDestroy(hit_);
            if (miss_) (void)optixProgramGroupDestroy(miss_);
            if (rg_) (void)optixProgramGroupDestroy(rg_);
            if (module_) (void)optixModuleDestroy(module_);
            if (ctx_) (void)optixDeviceContextDestroy(ctx_);
        } catch (...) {} // never throw from destructor
    }
    OptixProgramGroup make_group(const OptixProgramGroupDesc& desc) {
        OptixProgramGroupOptions opts = {};
        OptixProgramGroup pg = nullptr;
        char log[4096] = {}; size_t size = sizeof(log);
        auto result = optixProgramGroupCreate(ctx_, &desc, 1, &opts, log, &size, &pg);
        log[sizeof(log)-1] = 0;
        optix_check(result, "optixProgramGroupCreate", log);
        return pg;
    }
    void init(const std::string& ptx) {
        c10::cuda::CUDAGuard guard(device_);
        CUDA(cudaFree(nullptr)); // initialize/retain the CUDA runtime context
        CUcontext current = nullptr;
        if (cuCtxGetCurrent(&current) != CUDA_SUCCESS || !current)
            throw std::runtime_error("No current CUDA context");
        auto stream = c10::cuda::getCurrentCUDAStream(device_).stream();
        static std::once_flag init_flag;
        std::call_once(init_flag, [](){ OPTIX(optixInit()); });
        OptixDeviceContextOptions context_options = {};
        OPTIX(optixDeviceContextCreate(current, &context_options, &ctx_));
        CUDA(cudaEventCreateWithFlags(&previous_, cudaEventDisableTiming));

        // One non-indexed triangle soup. Primitive index == original triangle index.
        CUdeviceptr vertex_buffer = ptr(vertices_);
        unsigned int flags = OPTIX_GEOMETRY_FLAG_DISABLE_ANYHIT;
        OptixBuildInput input = {};
        input.type = OPTIX_BUILD_INPUT_TYPE_TRIANGLES;
        input.triangleArray.vertexBuffers = &vertex_buffer;
        input.triangleArray.numVertices = static_cast<unsigned int>(vertices_.size(0)*3);
        input.triangleArray.vertexFormat = OPTIX_VERTEX_FORMAT_FLOAT3;
        input.triangleArray.vertexStrideInBytes = sizeof(float3);
        input.triangleArray.flags = &flags;
        input.triangleArray.numSbtRecords = 1;
        OptixAccelBuildOptions build = {};
        build.buildFlags = OPTIX_BUILD_FLAG_PREFER_FAST_TRACE;
        build.operation = OPTIX_BUILD_OPERATION_BUILD;
        OptixAccelBufferSizes sizes = {};
        OPTIX(optixAccelComputeMemoryUsage(ctx_, &build, &input, 1, &sizes));
        auto scratch = bytes(sizes.tempSizeInBytes);
        gas_ = bytes(sizes.outputSizeInBytes);
        OPTIX(optixAccelBuild(ctx_, stream, &build, &input, 1,
                             ptr(scratch), sizes.tempSizeInBytes, ptr(gas_),
                             sizes.outputSizeInBytes, &handle_, nullptr, 0));
        // Build once. Scratch is released only after its use is complete.
        CUDA(cudaStreamSynchronize(stream));

        OptixModuleCompileOptions mc = {};
        mc.optLevel = OPTIX_COMPILE_OPTIMIZATION_DEFAULT;
        mc.debugLevel = OPTIX_COMPILE_DEBUG_LEVEL_NONE;
        OptixPipelineCompileOptions pc = {};
        pc.traversableGraphFlags = OPTIX_TRAVERSABLE_GRAPH_FLAG_ALLOW_SINGLE_GAS;
        pc.numPayloadValues = 4;
        pc.numAttributeValues = 2;
        pc.pipelineLaunchParamsVariableName = "params";
#if OPTIX_VERSION >= 90100
        pc.pipelineLaunchParamsSizeInBytes = sizeof(Params);
#endif
        pc.usesPrimitiveTypeFlags = OPTIX_PRIMITIVE_TYPE_FLAGS_TRIANGLE;
        char log[8192] = {}; size_t size = sizeof(log);
        auto r = optixModuleCreate(ctx_, &mc, &pc, ptx.data(), ptx.size(), log, &size, &module_);
        log[sizeof(log)-1] = 0;
        optix_check(r, "optixModuleCreate", log);

        OptixProgramGroupDesc desc = {};
        desc.kind = OPTIX_PROGRAM_GROUP_KIND_RAYGEN;
        desc.raygen.module = module_; desc.raygen.entryFunctionName = "__raygen__trace";
        rg_ = make_group(desc);
        desc = {}; desc.kind = OPTIX_PROGRAM_GROUP_KIND_MISS;
        desc.miss.module = module_; desc.miss.entryFunctionName = "__miss__empty";
        miss_ = make_group(desc);
        desc = {}; desc.kind = OPTIX_PROGRAM_GROUP_KIND_HITGROUP;
        desc.hitgroup.moduleCH = module_; desc.hitgroup.entryFunctionNameCH = "__closesthit__triangle";
        hit_ = make_group(desc);
        OptixProgramGroup groups[] = {rg_, miss_, hit_};
        OptixPipelineLinkOptions link = {}; link.maxTraceDepth = 1;
        std::memset(log, 0, sizeof(log)); size = sizeof(log);
        r = optixPipelineCreate(ctx_, &pc, &link, groups, 3, log, &size, &pipeline_);
        log[sizeof(log)-1] = 0;
        optix_check(r, "optixPipelineCreate", log);
        OptixStackSizes stack = {};
        for (auto g : groups) OPTIX(optixUtilAccumulateStackSizes(g, &stack, pipeline_));
        unsigned int dc_trav = 0, dc_state = 0, continuation = 0;
        OPTIX(optixUtilComputeStackSizes(&stack, 1, 0, 0, &dc_trav, &dc_state, &continuation));
        OPTIX(optixPipelineSetStackSize(pipeline_, dc_trav, dc_state, continuation, 1));

        Record records[3] = {};
        for (int i=0; i<3; ++i) OPTIX(optixSbtRecordPackHeader(groups[i], &records[i]));
        sbt_records_ = bytes(sizeof(records));
        CUDA(cudaMemcpyAsync(sbt_records_.data_ptr(), records, sizeof(records), cudaMemcpyHostToDevice, stream));
        CUDA(cudaStreamSynchronize(stream));
        sbt_.raygenRecord = ptr(sbt_records_);
        sbt_.missRecordBase = ptr(sbt_records_) + sizeof(Record);
        sbt_.missRecordStrideInBytes = sizeof(Record); sbt_.missRecordCount = 1;
        sbt_.hitgroupRecordBase = ptr(sbt_records_) + 2*sizeof(Record);
        sbt_.hitgroupRecordStrideInBytes = sizeof(Record); sbt_.hitgroupRecordCount = 1;
    }
public:
    Scene(at::Tensor vertices, const std::string& ptx) : vertices_(std::move(vertices)), device_(vertices_.get_device()) {
        TORCH_CHECK(vertices_.is_cuda() && vertices_.scalar_type()==at::kFloat && vertices_.is_contiguous(), "vertices must be contiguous CUDA float32");
        TORCH_CHECK(vertices_.dim()==3 && vertices_.size(0)>0 && vertices_.size(0)<=0xffffffffu/3 && vertices_.size(1)==3 && vertices_.size(2)==3, "vertices must be [T,3,3]");
        try { init(ptx); } catch (...) { cleanup(); throw; }
    }
    Scene(const Scene&) = delete;
    Scene& operator=(const Scene&) = delete;
    ~Scene() { cleanup(); }
    int64_t gas_bytes() const { return gas_.numel(); }
    std::tuple<at::Tensor, at::Tensor> trace(const at::Tensor& origin, const at::Tensor& directions, float tmin=0.001f, float tmax=1e16f) {
        auto valid = [&](const at::Tensor& x) { return x.is_cuda() && x.get_device()==device_ && x.scalar_type()==at::kFloat && x.is_contiguous(); };
        TORCH_CHECK(valid(origin) && origin.dim()==1 && origin.size(0)==3, "origin must be contiguous CUDA float32 [3] on scene device");
        TORCH_CHECK(valid(directions) && directions.dim()==2 && directions.size(1)==3 && directions.size(0)>0 && directions.size(0)<=0x7fffffffu, "directions must be contiguous CUDA float32 [N,3] on scene device");
        TORCH_CHECK(tmin>=0 && tmax>tmin, "invalid ray interval");
        c10::cuda::CUDAGuard guard(device_);
        auto torch_stream = c10::cuda::getCurrentCUDAStream(device_);
        auto stream = torch_stream.stream();
        c10::cuda::CUDACachingAllocator::recordStream(origin.storage().data_ptr(), torch_stream);
        c10::cuda::CUDACachingAllocator::recordStream(directions.storage().data_ptr(), torch_stream);
        if (launched_) CUDA(cudaStreamWaitEvent(stream, previous_, 0));
        auto n = directions.size(0);
        auto tri = at::empty({n}, directions.options().dtype(at::kInt));
        auto tuv = at::empty({n,3}, directions.options());
        Params params = {handle_, reinterpret_cast<const float3*>(origin.data_ptr<float>()),
                         reinterpret_cast<const float3*>(directions.data_ptr<float>()), tri.data_ptr<int>(),
                         reinterpret_cast<float3*>(tuv.data_ptr<float>()), static_cast<unsigned int>(n), tmin, tmax};
        // Only the tiny launch descriptor crosses the host boundary. Pinned ATen
        // storage + nonblocking copy gives allocator-managed async source lifetime.
        auto host = at::empty({static_cast<int64_t>(sizeof(Params))}, at::TensorOptions().device(at::kCPU).dtype(at::kByte).pinned_memory(true));
        std::memcpy(host.data_ptr(), &params, sizeof(params));
        auto dev = bytes(sizeof(params));
        dev.copy_(host, true);
        unsigned int width = static_cast<unsigned int>(std::min<int64_t>(n, 1024));
        unsigned int height = static_cast<unsigned int>((n+width-1)/width);
        OPTIX(optixLaunch(pipeline_, stream, ptr(dev), sizeof(params), &sbt_, width, height, 1));
        CUDA(cudaEventRecord(previous_, stream));
        launched_ = true;
        // Caller must establish producer ordering as with normal PyTorch ops.
        return {tri, tuv};
    }
};

PYBIND11_MODULE(TORCH_EXTENSION_NAME, m) {
    m.def("sdk_version", [](){ return OPTIX_VERSION; });
    py::class_<Scene>(m, "Scene")
        .def(py::init<at::Tensor,const std::string&>())
        .def("gas_bytes", &Scene::gas_bytes)
        .def("trace", &Scene::trace, py::arg("origin"), py::arg("directions"), py::arg("tmin")=0.001f, py::arg("tmax")=1e16f);
}
