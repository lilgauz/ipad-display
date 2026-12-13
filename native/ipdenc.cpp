// ipdenc.exe: the iPad Display host's GPU video encoder.
//
// Captures one screen with DXGI Desktop Duplication, converts it to NV12
// (and shrinks it, if asked) with the GPU's video processor, and encodes it
// to H.264 with that same GPU's hardware encoder through Media Foundation
// (Intel Quick Sync, NVIDIA NVENC or AMD AMF, whichever card draws the
// screen). The picture never leaves video memory: no 15 MB copy to RAM, no
// CPU colour conversion, which is where the Python path spends its time.
//
// The host starts it with the screen's desktop rectangle and talks to it
// over stdin/stdout:
//   host -> helper: one byte per request: 'F' encode the newest frame,
//                   'K' the same as a key frame, 'Q' quit.
//                   The host may send the next request before the last
//                   answer arrives; answers come back in order, and the
//                   encoder works on more than one frame at a time.
//   helper -> host: one packet per request: uint32 length (little endian),
//                   uint8 flags (1 = key frame, 0x80 = info text), then the
//                   H.264 Annex B bytes (SPS/PPS included on key frames).
// The first packet is an info packet (flags 0x80) once everything is ready.
// Errors go to stderr as text; the exit code says what failed (see main).
//
// Build (CI): cl /nologo /O2 /EHsc /std:c++17 ipdenc.cpp /link d3d11.lib dxgi.lib mfplat.lib mfuuid.lib mf.lib ole32.lib

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d11_1.h>
#include <d3d10.h>          // ID3D10Multithread
#include <dxgi1_2.h>
#include <mfapi.h>
#include <mfidl.h>
#include <mftransform.h>
#include <mferror.h>
#include <codecapi.h>
#include <strmif.h>
#include <io.h>
#include <fcntl.h>
#include <process.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <string>
#include <vector>
#include <atomic>
#include <mutex>
#include <thread>
#include <deque>
#include <algorithm>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")
#pragma comment(lib, "mfplat.lib")
#pragma comment(lib, "mfuuid.lib")
#pragma comment(lib, "mf.lib")
#pragma comment(lib, "ole32.lib")

// Not in every SDK's headers (MinGW lacks them): the adapter filter for
// MFTEnum2, and MFTEnum2 itself (Windows 10 1703+), loaded at run time.
static const IID kIID_ICodecAPI = {0x901db4c7, 0x31ce, 0x41a2, {0x85, 0xdc, 0x8f, 0xa0, 0xbf, 0x41, 0xb8, 0xda}};
static const GUID kAdapterLuid = {0x1d39518c, 0xe220, 0x4da8, {0xa0, 0x7f, 0xba, 0x17, 0x25, 0x52, 0xd6, 0xb1}};
typedef HRESULT(WINAPI* MFTEnum2Fn)(GUID, UINT32, const MFT_REGISTER_TYPE_INFO*, const MFT_REGISTER_TYPE_INFO*,
                                    IMFAttributes*, IMFActivate***, UINT32*);

template <class T> struct Ptr {          // a minimal COM smart pointer
    T* p = nullptr;
    Ptr() {}
    ~Ptr() { reset(); }
    Ptr(const Ptr&) = delete;
    Ptr& operator=(const Ptr&) = delete;
    void reset() { if (p) { p->Release(); p = nullptr; } }
    T** operator&() { reset(); return &p; }
    T* operator->() const { return p; }
    operator T*() const { return p; }
};

static void logf(const char* fmt, ...) {
    va_list a;
    va_start(a, fmt);
    vfprintf(stderr, fmt, a);
    va_end(a);
    fputc('\n', stderr);
    fflush(stderr);
}

#define CHECK(expr, code, what) do { HRESULT _hr = (expr); if (FAILED(_hr)) { \
    logf("ipdenc: %s failed (0x%08lx)", what, (unsigned long)_hr); _exit(code); } } while (0)

static std::string narrow(const wchar_t* w) {
    char buf[512];
    int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, buf, sizeof(buf), nullptr, nullptr);
    return n > 0 ? std::string(buf) : std::string();
}

// ------------------------------------------------------------------ options
struct Opts {
    int left = 0, top = 0, width = 0, height = 0;
    int ow = 0, oh = 0, fps = 60;
    unsigned bitrate = 20000000;
};

static Opts parse(int argc, char** argv) {
    Opts o;
    for (int i = 1; i + 1 < argc; i += 2) {
        std::string k = argv[i];
        long v = strtol(argv[i + 1], nullptr, 10);
        if (k == "--left") o.left = (int)v;
        else if (k == "--top") o.top = (int)v;
        else if (k == "--width") o.width = (int)v;
        else if (k == "--height") o.height = (int)v;
        else if (k == "--out-width") o.ow = (int)v;
        else if (k == "--out-height") o.oh = (int)v;
        else if (k == "--fps") o.fps = (int)v;
        else if (k == "--bitrate") o.bitrate = (unsigned)v;
    }
    if (o.ow <= 0) o.ow = o.width;
    if (o.oh <= 0) o.oh = o.height;
    o.ow &= ~1; o.oh &= ~1;
    return o;
}

// ------------------------------------------------------------------ output
static std::mutex g_out;

static void send_packet(const void* data, uint32_t len, uint8_t flags) {
    std::lock_guard<std::mutex> l(g_out);
    uint8_t head[5];
    memcpy(head, &len, 4);
    head[4] = flags;
    fwrite(head, 1, 5, stdout);
    if (len) fwrite(data, 1, len, stdout);
    fflush(stdout);
}

static void send_info(const std::string& s) { send_packet(s.data(), (uint32_t)s.size(), 0x80); }

// ------------------------------------------------------------------ capture
struct Capture {
    Ptr<IDXGIAdapter1> adapter;
    Ptr<IDXGIOutput1> output;
    Ptr<ID3D11Device> dev;
    Ptr<ID3D11DeviceContext> ctx;
    Ptr<IDXGIOutputDuplication> dup;
    Ptr<ID3D11Texture2D> latest;        // newest desktop picture (BGRA), a GPU copy
    DXGI_ADAPTER_DESC1 adesc{};
    bool have = false, lost = false;
    long frames = 0;

    bool find(const Opts& o) {
        Ptr<IDXGIFactory1> fac;
        CHECK(CreateDXGIFactory1(__uuidof(IDXGIFactory1), (void**)&fac), 10, "CreateDXGIFactory1");
        for (UINT a = 0;; a++) {
            Ptr<IDXGIAdapter1> ad;
            if (fac->EnumAdapters1(a, &ad) == DXGI_ERROR_NOT_FOUND) break;
            for (UINT i = 0;; i++) {
                Ptr<IDXGIOutput> out;
                if (ad->EnumOutputs(i, &out) == DXGI_ERROR_NOT_FOUND) break;
                DXGI_OUTPUT_DESC d;
                out->GetDesc(&d);
                RECT r = d.DesktopCoordinates;
                if (r.left == o.left && r.top == o.top && r.right - r.left == o.width && r.bottom - r.top == o.height) {
                    if (d.Rotation != DXGI_MODE_ROTATION_IDENTITY && d.Rotation != DXGI_MODE_ROTATION_UNSPECIFIED) {
                        logf("ipdenc: the screen is rotated; the host's own path handles that");
                        _exit(13);
                    }
                    CHECK(out->QueryInterface(__uuidof(IDXGIOutput1), (void**)&output), 11, "IDXGIOutput1");
                    adapter.p = ad.p; ad.p = nullptr;
                    adapter->GetDesc1(&adesc);
                    return true;
                }
            }
        }
        return false;
    }

    void make_device() {
        D3D_FEATURE_LEVEL fl[] = {D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0};
        UINT flags = D3D11_CREATE_DEVICE_VIDEO_SUPPORT | D3D11_CREATE_DEVICE_BGRA_SUPPORT;
        HRESULT hr = D3D11CreateDevice(adapter, D3D_DRIVER_TYPE_UNKNOWN, nullptr, flags, fl, 2,
                                       D3D11_SDK_VERSION, &dev, nullptr, &ctx);
        if (FAILED(hr))
            hr = D3D11CreateDevice(adapter, D3D_DRIVER_TYPE_UNKNOWN, nullptr, flags, fl + 1, 1,
                                   D3D11_SDK_VERSION, &dev, nullptr, &ctx);
        CHECK(hr, 12, "D3D11CreateDevice");
        Ptr<ID3D10Multithread> mt;          // Media Foundation uses the device from its own threads
        if (SUCCEEDED(dev->QueryInterface(__uuidof(ID3D10Multithread), (void**)&mt)))
            mt->SetMultithreadProtected(TRUE);
    }

    HRESULT duplicate() {
        dup.reset();
        return output->DuplicateOutput(dev, &dup);
    }

    void ensure_latest(const D3D11_TEXTURE2D_DESC& src) {
        if (latest) {
            D3D11_TEXTURE2D_DESC d;
            latest->GetDesc(&d);
            if (d.Width == src.Width && d.Height == src.Height && d.Format == src.Format) return;
            latest.reset();
        }
        D3D11_TEXTURE2D_DESC d{};
        d.Width = src.Width; d.Height = src.Height; d.MipLevels = 1; d.ArraySize = 1;
        d.Format = src.Format; d.SampleDesc.Count = 1; d.Usage = D3D11_USAGE_DEFAULT;
        d.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
        CHECK(dev->CreateTexture2D(&d, nullptr, &latest), 14, "CreateTexture2D(latest)");
    }

    // Take the newest picture, if there is one since the last call. Done on
    // the encoding thread, right before converting: a separate capture thread
    // blocked in AcquireNextFrame holds the device's lock and stalled the
    // encoder for up to its whole timeout (350 ms a frame on a still screen).
    // waitMs > 0 only until the first picture arrives.
    void take(UINT waitMs) {
        for (int attempt = 0; attempt < 3; attempt++) {
            if (!dup) {
                HRESULT hr = duplicate();
                if (FAILED(hr)) {
                    if (hr == E_ACCESSDENIED || hr == DXGI_ERROR_UNSUPPORTED || hr == DXGI_ERROR_SESSION_DISCONNECTED ||
                        hr == DXGI_ERROR_NOT_CURRENTLY_AVAILABLE)
                        return;           // secure desktop (UAC) or busy: keep the last picture for now
                    logf("ipdenc: DuplicateOutput failed (0x%08lx)", (unsigned long)hr);
                    lost = true;
                    return;
                }
                waitMs = waitMs ? waitMs : 50;   // a new duplication hands over the current picture first
            }
            DXGI_OUTDUPL_FRAME_INFO info;
            Ptr<IDXGIResource> res;
            HRESULT hr = dup->AcquireNextFrame(waitMs, &info, &res);
            if (hr == DXGI_ERROR_WAIT_TIMEOUT) return;          // nothing new: the last picture stands
            if (hr == DXGI_ERROR_ACCESS_LOST) { dup.reset(); continue; }
            if (FAILED(hr)) {
                logf("ipdenc: AcquireNextFrame failed (0x%08lx)", (unsigned long)hr);
                dup.reset();
                continue;
            }
            if (info.LastPresentTime.QuadPart != 0 || !have) {   // a new picture, not only the pointer
                Ptr<ID3D11Texture2D> tex;
                if (SUCCEEDED(res->QueryInterface(__uuidof(ID3D11Texture2D), (void**)&tex))) {
                    D3D11_TEXTURE2D_DESC d;
                    tex->GetDesc(&d);
                    ensure_latest(d);
                    ctx->CopyResource(latest, tex);
                    have = true;
                    frames++;
                }
            }
            dup->ReleaseFrame();
            return;
        }
    }
};

// ------------------------------------------------------------------ colour conversion
struct Convert {
    Ptr<ID3D11VideoDevice> vdev;
    Ptr<ID3D11VideoContext> vctx;
    Ptr<ID3D11VideoProcessorEnumerator> en;
    Ptr<ID3D11VideoProcessor> vp;
    Ptr<ID3D11VideoProcessorInputView> inView;
    ID3D11Texture2D* inTex = nullptr;      // the texture inView was made for
    static const int N = 6;                // NV12 surfaces in turn (the encoder may still read several)
    Ptr<ID3D11Texture2D> nv12[N];
    Ptr<ID3D11VideoProcessorOutputView> outView[N];
    int next = 0;

    void init(Capture& c, const Opts& o) {
        CHECK(c.dev->QueryInterface(__uuidof(ID3D11VideoDevice), (void**)&vdev), 20, "ID3D11VideoDevice");
        CHECK(c.ctx->QueryInterface(__uuidof(ID3D11VideoContext), (void**)&vctx), 21, "ID3D11VideoContext");
        D3D11_VIDEO_PROCESSOR_CONTENT_DESC cd{};
        cd.InputFrameFormat = D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE;
        cd.InputFrameRate = {(UINT)o.fps, 1};
        cd.InputWidth = o.width; cd.InputHeight = o.height;
        cd.OutputFrameRate = {(UINT)o.fps, 1};
        cd.OutputWidth = o.ow; cd.OutputHeight = o.oh;
        cd.Usage = D3D11_VIDEO_USAGE_OPTIMAL_SPEED;
        CHECK(vdev->CreateVideoProcessorEnumerator(&cd, &en), 22, "CreateVideoProcessorEnumerator");
        CHECK(vdev->CreateVideoProcessor(en, 0, &vp), 23, "CreateVideoProcessor");
        for (int i = 0; i < N; i++) {
            D3D11_TEXTURE2D_DESC d{};
            d.Width = o.ow; d.Height = o.oh; d.MipLevels = 1; d.ArraySize = 1;
            d.Format = DXGI_FORMAT_NV12; d.SampleDesc.Count = 1; d.Usage = D3D11_USAGE_DEFAULT;
            d.BindFlags = D3D11_BIND_RENDER_TARGET;
            CHECK(c.dev->CreateTexture2D(&d, nullptr, &nv12[i]), 24, "CreateTexture2D(NV12)");
            D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC ov{};
            ov.ViewDimension = D3D11_VPOV_DIMENSION_TEXTURE2D;
            CHECK(vdev->CreateVideoProcessorOutputView(nv12[i], en, &ov, &outView[i]), 25, "CreateVideoProcessorOutputView");
        }
        RECT src{0, 0, o.width, o.height}, dst{0, 0, o.ow, o.oh};
        vctx->VideoProcessorSetStreamFrameFormat(vp, 0, D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE);
        vctx->VideoProcessorSetStreamSourceRect(vp, 0, TRUE, &src);
        vctx->VideoProcessorSetStreamDestRect(vp, 0, TRUE, &dst);
        vctx->VideoProcessorSetOutputTargetRect(vp, TRUE, &dst);
        vctx->VideoProcessorSetStreamAutoProcessingMode(vp, 0, FALSE);
        // Desktop RGB (full range) in, BT.601 limited-range YUV out: the same as
        // the host's other encoders, and what the stream's colour info says.
        Ptr<ID3D11VideoContext1> v1;
        if (SUCCEEDED(vctx->QueryInterface(__uuidof(ID3D11VideoContext1), (void**)&v1))) {
            v1->VideoProcessorSetStreamColorSpace1(vp, 0, DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709);
            v1->VideoProcessorSetOutputColorSpace1(vp, DXGI_COLOR_SPACE_YCBCR_STUDIO_G22_LEFT_P601);
        } else {
            D3D11_VIDEO_PROCESSOR_COLOR_SPACE in{}, out{};
            in.RGB_Range = 0;                 // full
            out.YCbCr_Matrix = 0;             // BT.601
            out.Nominal_Range = D3D11_VIDEO_PROCESSOR_NOMINAL_RANGE_16_235;
            vctx->VideoProcessorSetStreamColorSpace(vp, 0, &in);
            vctx->VideoProcessorSetOutputColorSpace(vp, &out);
        }
    }

    // Convert the newest picture into the next NV12 surface; returns it.
    ID3D11Texture2D* run(Capture& c) {
        if (inTex != c.latest.p) {
            inView.reset();
            D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC iv{};
            iv.ViewDimension = D3D11_VPIV_DIMENSION_TEXTURE2D;
            CHECK(vdev->CreateVideoProcessorInputView(c.latest, en, &iv, &inView), 26, "CreateVideoProcessorInputView");
            inTex = c.latest.p;
        }
        int i = next;
        next = (next + 1) % N;
        D3D11_VIDEO_PROCESSOR_STREAM s{};
        s.Enable = TRUE;
        s.pInputSurface = inView;
        CHECK(vctx->VideoProcessorBlt(vp, outView[i], 0, 1, &s), 27, "VideoProcessorBlt");
        return nv12[i];
    }
};

// ------------------------------------------------------------------ encoder
struct Encoder {
    Ptr<IMFTransform> mft;
    Ptr<IMFMediaEventGenerator> events;
    Ptr<ICodecAPI> codec;
    Ptr<IMFDXGIDeviceManager> devman;
    UINT resetToken = 0;
    DWORD inId = 0, outId = 0;
    bool providesSamples = false;
    DWORD outSize = 0;
    int needInput = 0;
    LONGLONG t = 0, dur = 0;
    std::string name;
    std::vector<uint8_t> seqHeader;       // SPS/PPS, if the encoder keeps them out of band

    static void setu(ICodecAPI* c, const GUID& g, ULONG v) {
        VARIANT var; VariantInit(&var); var.vt = VT_UI4; var.ulVal = v;
        c->SetValue(&g, &var);
    }
    static void setb(ICodecAPI* c, const GUID& g, bool v) {
        VARIANT var; VariantInit(&var); var.vt = VT_BOOL; var.boolVal = v ? VARIANT_TRUE : VARIANT_FALSE;
        c->SetValue(&g, &var);
    }

    void pick(const Capture& c) {
        MFT_REGISTER_TYPE_INFO in{MFMediaType_Video, MFVideoFormat_NV12};
        MFT_REGISTER_TYPE_INFO out{MFMediaType_Video, MFVideoFormat_H264};
        IMFActivate** acts = nullptr;
        UINT32 n = 0;
        // The encoder on the card that draws the screen (Windows 10 1703+).
        Ptr<IMFAttributes> want;
        HRESULT hr = MFCreateAttributes(&want, 1);
        if (SUCCEEDED(hr)) hr = want->SetBlob(kAdapterLuid, (const UINT8*)&c.adesc.AdapterLuid, sizeof(LUID));
        MFTEnum2Fn enum2 = (MFTEnum2Fn)(void*)GetProcAddress(GetModuleHandleW(L"mfplat.dll"), "MFTEnum2");
        if (!enum2) hr = E_NOTIMPL;
        if (SUCCEEDED(hr))
            hr = enum2(MFT_CATEGORY_VIDEO_ENCODER, MFT_ENUM_FLAG_HARDWARE | MFT_ENUM_FLAG_SORTANDFILTER,
                          &in, &out, want, &acts, &n);
        if (FAILED(hr) || n == 0) {
            if (acts) { for (UINT32 i = 0; i < n; i++) acts[i]->Release(); CoTaskMemFree(acts); acts = nullptr; }
            n = 0;
            CHECK(MFTEnumEx(MFT_CATEGORY_VIDEO_ENCODER, MFT_ENUM_FLAG_HARDWARE | MFT_ENUM_FLAG_SORTANDFILTER,
                            &in, &out, &acts, &n), 30, "MFTEnumEx");
        }
        if (n == 0) { logf("ipdenc: no hardware H.264 encoder on this card"); _exit(31); }
        // Prefer the one from the card's own vendor, if the list isn't filtered already.
        wchar_t ven[16];
        swprintf(ven, 16, L"VEN_%04X", c.adesc.VendorId);
        UINT32 pickI = 0;
        for (UINT32 i = 0; i < n; i++) {
            wchar_t* v = nullptr; UINT32 len = 0;
            if (SUCCEEDED(acts[i]->GetAllocatedString(MFT_ENUM_HARDWARE_VENDOR_ID_Attribute, &v, &len))) {
                bool same = wcsstr(v, ven) != nullptr;
                CoTaskMemFree(v);
                if (same) { pickI = i; break; }
            }
        }
        wchar_t* fn = nullptr; UINT32 fl = 0;
        if (SUCCEEDED(acts[pickI]->GetAllocatedString(MFT_FRIENDLY_NAME_Attribute, &fn, &fl))) {
            name = narrow(fn);
            CoTaskMemFree(fn);
        }
        HRESULT ahr = acts[pickI]->ActivateObject(__uuidof(IMFTransform), (void**)&mft);
        for (UINT32 i = 0; i < n; i++) acts[i]->Release();
        CoTaskMemFree(acts);
        CHECK(ahr, 32, "ActivateObject(encoder)");
    }

    void init(Capture& c, const Opts& o) {
        pick(c);
        Ptr<IMFAttributes> attrs;
        CHECK(mft->GetAttributes(&attrs), 33, "GetAttributes");
        CHECK(attrs->SetUINT32(MF_TRANSFORM_ASYNC_UNLOCK, TRUE), 34, "async unlock");
        attrs->SetUINT32(MF_LOW_LATENCY, TRUE);
        CHECK(mft->QueryInterface(__uuidof(IMFMediaEventGenerator), (void**)&events), 35, "IMFMediaEventGenerator");

        CHECK(MFCreateDXGIDeviceManager(&resetToken, &devman), 36, "MFCreateDXGIDeviceManager");
        CHECK(devman->ResetDevice(c.dev, resetToken), 37, "ResetDevice");
        CHECK(mft->ProcessMessage(MFT_MESSAGE_SET_D3D_MANAGER, (ULONG_PTR)devman.p), 38, "SET_D3D_MANAGER");

        if (FAILED(mft->GetStreamIDs(1, &inId, 1, &outId))) { inId = 0; outId = 0; }

        if (SUCCEEDED(mft->QueryInterface(kIID_ICodecAPI, (void**)&codec))) {
            setb(codec, CODECAPI_AVLowLatencyMode, true);
            setu(codec, CODECAPI_AVEncCommonRateControlMode, eAVEncCommonRateControlMode_UnconstrainedVBR);
            setu(codec, CODECAPI_AVEncCommonMeanBitRate, o.bitrate);
            setu(codec, CODECAPI_AVEncMPVDefaultBPictureCount, 0);
            setu(codec, CODECAPI_AVEncMPVGOPSize, 0xFFFF);      // key frames only when the host asks
            setu(codec, CODECAPI_AVEncCommonQualityVsSpeed, 100); // speed
        }

        Ptr<IMFMediaType> ot;
        CHECK(MFCreateMediaType(&ot), 39, "MFCreateMediaType");
        ot->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
        ot->SetGUID(MF_MT_SUBTYPE, MFVideoFormat_H264);
        ot->SetUINT32(MF_MT_AVG_BITRATE, o.bitrate);
        MFSetAttributeSize(ot, MF_MT_FRAME_SIZE, o.ow, o.oh);
        MFSetAttributeRatio(ot, MF_MT_FRAME_RATE, o.fps, 1);
        MFSetAttributeRatio(ot, MF_MT_PIXEL_ASPECT_RATIO, 1, 1);
        ot->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
        ot->SetUINT32(MF_MT_MPEG2_PROFILE, eAVEncH264VProfile_High);
        ot->SetUINT32(MF_MT_YUV_MATRIX, MFVideoTransferMatrix_BT601);
        ot->SetUINT32(MF_MT_VIDEO_NOMINAL_RANGE, MFNominalRange_16_235);
        HRESULT hr = mft->SetOutputType(outId, ot, 0);
        if (FAILED(hr)) {                 // some encoders only take Main
            ot->SetUINT32(MF_MT_MPEG2_PROFILE, eAVEncH264VProfile_Main);
            hr = mft->SetOutputType(outId, ot, 0);
        }
        CHECK(hr, 40, "SetOutputType");

        Ptr<IMFMediaType> it;
        bool set = false;
        for (DWORD i = 0; !set; i++) {
            Ptr<IMFMediaType> cand;
            if (FAILED(mft->GetInputAvailableType(inId, i, &cand))) break;
            GUID sub;
            if (SUCCEEDED(cand->GetGUID(MF_MT_SUBTYPE, &sub)) && sub == MFVideoFormat_NV12) {
                MFSetAttributeSize(cand, MF_MT_FRAME_SIZE, o.ow, o.oh);
                MFSetAttributeRatio(cand, MF_MT_FRAME_RATE, o.fps, 1);
                set = SUCCEEDED(mft->SetInputType(inId, cand, 0));
            }
        }
        if (!set) {
            CHECK(MFCreateMediaType(&it), 41, "MFCreateMediaType(in)");
            it->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
            it->SetGUID(MF_MT_SUBTYPE, MFVideoFormat_NV12);
            MFSetAttributeSize(it, MF_MT_FRAME_SIZE, o.ow, o.oh);
            MFSetAttributeRatio(it, MF_MT_FRAME_RATE, o.fps, 1);
            MFSetAttributeRatio(it, MF_MT_PIXEL_ASPECT_RATIO, 1, 1);
            it->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
            CHECK(mft->SetInputType(inId, it, 0), 42, "SetInputType");
        }

        MFT_OUTPUT_STREAM_INFO si{};
        if (SUCCEEDED(mft->GetOutputStreamInfo(outId, &si))) {
            providesSamples = (si.dwFlags & (MFT_OUTPUT_STREAM_PROVIDES_SAMPLES | MFT_OUTPUT_STREAM_CAN_PROVIDE_SAMPLES)) != 0;
            outSize = si.cbSize;
        }
        if (!outSize) outSize = o.ow * o.oh * 3 / 2;
        grab_header();
        dur = 10000000LL / o.fps;
        CHECK(mft->ProcessMessage(MFT_MESSAGE_COMMAND_FLUSH, 0), 43, "FLUSH");
        CHECK(mft->ProcessMessage(MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, 0), 44, "BEGIN_STREAMING");
        CHECK(mft->ProcessMessage(MFT_MESSAGE_NOTIFY_START_OF_STREAM, 0), 45, "START_OF_STREAM");
    }

    void grab_header() {
        Ptr<IMFMediaType> cur;
        if (FAILED(mft->GetOutputCurrentType(outId, &cur))) return;
        UINT32 len = 0;
        if (SUCCEEDED(cur->GetBlobSize(MF_MT_MPEG_SEQUENCE_HEADER, &len)) && len) {
            seqHeader.resize(len);
            cur->GetBlob(MF_MT_MPEG_SEQUENCE_HEADER, seqHeader.data(), len, nullptr);
        }
    }

    static bool has_sps(const uint8_t* p, size_t n) {
        for (size_t i = 0; i + 3 < n; i++)
            if (p[i] == 0 && p[i + 1] == 0 && p[i + 2] == 1 && (p[i + 3] & 0x1F) == 7) return true;
        return false;
    }

    // Hand one NV12 surface to the encoder; its packet comes back later
    // with a METransformHaveOutput event.
    void submit(ID3D11Texture2D* tex, bool key) {
        Ptr<IMFMediaBuffer> buf;
        CHECK(MFCreateDXGISurfaceBuffer(__uuidof(ID3D11Texture2D), tex, 0, FALSE, &buf), 52, "MFCreateDXGISurfaceBuffer");
        Ptr<IMF2DBuffer> b2;
        DWORD len = 0;
        if (SUCCEEDED(buf->QueryInterface(__uuidof(IMF2DBuffer), (void**)&b2)) && SUCCEEDED(b2->GetContiguousLength(&len)))
            buf->SetCurrentLength(len);
        Ptr<IMFSample> s;
        CHECK(MFCreateSample(&s), 53, "MFCreateSample");
        s->AddBuffer(buf);
        s->SetSampleTime(t);
        s->SetSampleDuration(dur);
        t += dur;
        if (key && codec) setu(codec, CODECAPI_AVEncVideoForceKeyFrame, 1);
        CHECK(mft->ProcessInput(inId, s, 0), 54, "ProcessInput");
        needInput--;
    }

    // ProcessOutput once; send it if asked. Returns true if a packet went out.
    bool drain_one(bool sendIt) {
        MFT_OUTPUT_DATA_BUFFER ob{};
        ob.dwStreamID = outId;
        Ptr<IMFSample> own;
        if (!providesSamples) {
            Ptr<IMFMediaBuffer> mb;
            CHECK(MFCreateSample(&own), 55, "MFCreateSample(out)");
            CHECK(MFCreateMemoryBuffer(outSize, &mb), 56, "MFCreateMemoryBuffer");
            own->AddBuffer(mb);
            ob.pSample = own;
        }
        DWORD status = 0;
        HRESULT hr = mft->ProcessOutput(0, 1, &ob, &status);
        if (ob.pEvents) ob.pEvents->Release();
        if (hr == MF_E_TRANSFORM_STREAM_CHANGE) {
            Ptr<IMFMediaType> nt;
            if (SUCCEEDED(mft->GetOutputAvailableType(outId, 0, &nt))) mft->SetOutputType(outId, nt, 0);
            grab_header();
            return false;
        }
        if (hr == MF_E_TRANSFORM_NEED_MORE_INPUT) return false;
        CHECK(hr, 57, "ProcessOutput");
        IMFSample* out = ob.pSample;
        bool sent = false;
        if (out && sendIt) {
            Ptr<IMFMediaBuffer> cb;
            if (SUCCEEDED(out->ConvertToContiguousBuffer(&cb))) {
                BYTE* p = nullptr; DWORD max = 0, cur = 0;
                if (SUCCEEDED(cb->Lock(&p, &max, &cur))) {
                    UINT32 clean = 0;
                    out->GetUINT32(MFSampleExtension_CleanPoint, &clean);
                    if (clean && !seqHeader.empty() && !has_sps(p, cur)) {
                        std::vector<uint8_t> all(seqHeader);
                        all.insert(all.end(), p, p + cur);
                        send_packet(all.data(), (uint32_t)all.size(), 1);
                    } else {
                        send_packet(p, cur, clean ? 1 : 0);
                    }
                    cb->Unlock();
                    sent = true;
                }
            }
        }
        if (providesSamples && out) out->Release();
        return sent;
    }
};

// ------------------------------------------------------------------ events
// The encoder's events arrive on a Media Foundation thread; the host's
// requests on a stdin thread. Both wake the main thread, which does all the
// D3D and encoder work, so one frame can be converted while the encoder is
// still busy with the one before.
struct Events : IMFAsyncCallback {
    IMFMediaEventGenerator* gen = nullptr;
    HANDLE wake = nullptr;
    std::mutex m;
    std::deque<MediaEventType> q;
    HRESULT failed = S_OK;

    STDMETHODIMP QueryInterface(REFIID riid, void** pp) override {
        if (riid == __uuidof(IUnknown) || riid == __uuidof(IMFAsyncCallback)) { *pp = this; return S_OK; }
        *pp = nullptr;
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return 2; }     // lives for the whole run
    STDMETHODIMP_(ULONG) Release() override { return 1; }
    STDMETHODIMP GetParameters(DWORD*, DWORD*) override { return E_NOTIMPL; }
    STDMETHODIMP Invoke(IMFAsyncResult* r) override {
        Ptr<IMFMediaEvent> ev;
        HRESULT hr = gen->EndGetEvent(r, &ev);
        MediaEventType t = MEUnknown;
        HRESULT st = S_OK;
        if (SUCCEEDED(hr)) { ev->GetType(&t); ev->GetStatus(&st); }
        {
            std::lock_guard<std::mutex> l(m);
            if (FAILED(hr)) failed = hr;
            else if (FAILED(st)) failed = st;
            else q.push_back(t);
        }
        if (SUCCEEDED(hr) && SUCCEEDED(st)) {
            HRESULT b = gen->BeginGetEvent(this, nullptr);
            if (FAILED(b)) { std::lock_guard<std::mutex> l(m); failed = b; }
        }
        SetEvent(wake);
        return S_OK;
    }
    void start() { CHECK(gen->BeginGetEvent(this, nullptr), 50, "BeginGetEvent"); }
};

struct Requests {
    HANDLE wake = nullptr;
    std::mutex m;
    std::deque<char> q;
    bool quit = false;
    void run() {
        for (;;) {
            int c = getchar();
            std::lock_guard<std::mutex> l(m);
            if (c == EOF || c == 'Q') { quit = true; SetEvent(wake); return; }
            if (c == 'F' || c == 'K') { q.push_back((char)c); SetEvent(wake); }
        }
    }
};

static double now_ms() {
    static LARGE_INTEGER f = [] { LARGE_INTEGER x; QueryPerformanceFrequency(&x); return x; }();
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return c.QuadPart * 1000.0 / f.QuadPart;
}

// ------------------------------------------------------------------ main
// Exit codes: 2 bad arguments, 3 screen not found, 10-14 capture setup,
// 20-27 colour conversion, 30-57 encoder. The host falls back to its own path.
// Without this, Windows shows a program that isn't DPI-aware every screen at
// its scaled size (2360x1640 at 150% looks like 1573x1093), and the screen
// the host asks for (in real pixels) isn't found.
static void dpi_aware() {
    HMODULE u = GetModuleHandleW(L"user32.dll");
    typedef BOOL(WINAPI * Ctx)(HANDLE);
    Ctx set = u ? (Ctx)(void*)GetProcAddress(u, "SetProcessDpiAwarenessContext") : nullptr;
    if (set && set((HANDLE)-4)) return;                     // per-monitor v2 (Windows 10 1703+)
    typedef BOOL(WINAPI * Old)();
    Old old = u ? (Old)(void*)GetProcAddress(u, "SetProcessDPIAware") : nullptr;
    if (old) old();
}

int main(int argc, char** argv) {
    dpi_aware();
    _setmode(_fileno(stdout), _O_BINARY);
    _setmode(_fileno(stdin), _O_BINARY);
    Opts o = parse(argc, argv);
    if (o.width <= 0 || o.height <= 0) { logf("ipdenc: give --left --top --width --height"); return 2; }
    CHECK(CoInitializeEx(nullptr, COINIT_MULTITHREADED), 4, "CoInitializeEx");
    CHECK(MFStartup(MF_VERSION, MFSTARTUP_LITE), 5, "MFStartup");

    Capture cap;
    if (!cap.find(o)) { logf("ipdenc: no screen at %d,%d %dx%d", o.left, o.top, o.width, o.height); return 3; }
    cap.make_device();
    HRESULT hr = cap.duplicate();
    if (FAILED(hr)) { logf("ipdenc: DuplicateOutput failed (0x%08lx)", (unsigned long)hr); return 15; }

    Convert conv;
    conv.init(cap, o);
    Encoder enc;
    enc.init(cap, o);

    cap.take(200);                        // the first picture

    char info[512];
    snprintf(info, sizeof(info), "{\"adapter\": \"%s\", \"vendor\": %u, \"encoder\": \"%s\", \"size\": [%d, %d]}",
             narrow(cap.adesc.Description).c_str(), cap.adesc.VendorId, enc.name.c_str(), o.ow, o.oh);
    send_info(info);
    logf("ipdenc: ready: %s", info);

    Events evs;
    evs.gen = enc.events;
    evs.wake = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    evs.start();
    Requests reqs;
    reqs.wake = evs.wake;
    std::thread(&Requests::run, &reqs).detach();

    const int MAX_IN_FLIGHT = Convert::N - 2;
    std::deque<double> sentAt;            // when each frame in the encoder went in
    double tTake = 0, tConv = 0, tEnc = 0, encMax = 0, nextLog = now_ms() + 5000;
    long nStat = 0;
    int deepest = 0;
    int code = 0;
    for (;;) {
        WaitForSingleObject(evs.wake, 100);
        std::deque<MediaEventType> got;
        HRESULT failed;
        {
            std::lock_guard<std::mutex> l(evs.m);
            got.swap(evs.q);
            failed = evs.failed;
        }
        if (FAILED(failed)) { logf("ipdenc: encoder event failed (0x%08lx)", (unsigned long)failed); code = 51; break; }
        for (MediaEventType e : got) {
            if (e == METransformNeedInput) enc.needInput++;
            else if (e == METransformHaveOutput) {
                if (enc.drain_one(!sentAt.empty()) && !sentAt.empty()) {
                    double d = now_ms() - sentAt.front();
                    sentAt.pop_front();
                    tEnc += d; encMax = std::max(encMax, d); nStat++;
                }
            }
        }
        bool quit;
        for (;;) {
            char c = 0;
            {
                std::lock_guard<std::mutex> l(reqs.m);
                quit = reqs.quit;
                if (quit || reqs.q.empty() || enc.needInput <= 0 || (int)sentAt.size() >= MAX_IN_FLIGHT) break;
                c = reqs.q.front();
                reqs.q.pop_front();
            }
            double a = now_ms();
            cap.take(cap.have ? 0 : 100);
            double b = now_ms();
            if (cap.lost) { code = 16; quit = true; break; }
            if (!cap.have) {
                if (sentAt.empty()) { send_packet(nullptr, 0, 0); continue; }
                std::lock_guard<std::mutex> l(reqs.m);
                reqs.q.push_front(c);     // answer in order: after the frames still in the encoder
                break;
            }
            ID3D11Texture2D* nv = conv.run(cap);
            double cc = now_ms();
            enc.submit(nv, c == 'K');
            sentAt.push_back(now_ms());
            deepest = std::max(deepest, (int)sentAt.size());
            tTake += b - a; tConv += cc - b;
        }
        if (quit) break;
        double n = now_ms();
        if (n >= nextLog && nStat > 0) {
            logf("ipdenc: stats: %ld frames in 5 s, capture %.1f ms, convert %.1f ms, encode %.1f ms (max %.1f), up to %d at once",
                 nStat, tTake / nStat, tConv / nStat, tEnc / nStat, encMax, deepest);
            tTake = tConv = tEnc = encMax = 0; nStat = 0; deepest = 0;
        }
        if (n >= nextLog) nextLog = n + 5000;
    }
    enc.mft->ProcessMessage(MFT_MESSAGE_NOTIFY_END_OF_STREAM, 0);
    MFShutdown();
    fflush(stdout);
    _exit(code);           // not return: the stdin thread may be holding stdin's lock

}
