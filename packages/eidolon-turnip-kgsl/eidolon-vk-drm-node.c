// VK_LAYER_EIDOLON_drm_node: pairs a GPU that has no DRM device (Turnip on
// Qualcomm's KGSL) with the display's DRM nodes, by adding
// VK_EXT_physical_device_drm to that physical device.
//
// Compositors with a Vulkan renderer (wlroots, gamescope) pick the Vulkan
// device whose VkPhysicalDeviceDrmPropertiesEXT names the DRM device they
// drive. Turnip on KGSL has no DRM node, so it never matches and they give
// up, although buffers do move between the two through dma-buf
// (VK_EXT_external_memory_dma_buf). This layer reports the display's nodes
// for such a device and takes the extension back out of vkCreateDevice, so
// the driver never sees it. A driver that names its own DRM nodes, and
// other vendors, pass through untouched.
//
// Settings (environment):
//   EIDOLON_VK_DRM_PRIMARY  primary node to report  (default /dev/dri/card0)
//   EIDOLON_VK_DRM_RENDER   render node to report   (default /dev/dri/renderD128)
//   EIDOLON_VK_DRM_VENDOR   PCI vendor ID to act on, hex (default 5143,
//                        Qualcomm); "any" for every device without the
//                        extension (tests)
//   EIDOLON_NO_DRM_NODE_LAYER=1  turns the layer off (in its manifest)
// Generic for KGSL GPUs: the nodes are settings, not facts about one phone.
#define _GNU_SOURCE
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <vulkan/vk_layer.h>
#include <vulkan/vulkan.h>

#define EXPORT __attribute__((visibility("default")))
#define LAYER_NAME "VK_LAYER_EIDOLON_drm_node"
#define MAX_OBJ 64

struct inst {
    VkInstance h;
    PFN_vkGetInstanceProcAddr gipa;
    PFN_vkDestroyInstance destroy;
    PFN_vkEnumeratePhysicalDevices enum_pd;
    PFN_vkEnumerateDeviceExtensionProperties enum_ext;
    PFN_vkGetPhysicalDeviceProperties props;
    PFN_vkGetPhysicalDeviceProperties2 props2;
    PFN_vkGetPhysicalDeviceProperties2KHR props2khr;
};
struct pdev { VkPhysicalDevice h; struct inst *in; int act; };
struct dev { VkDevice h; PFN_vkGetDeviceProcAddr gdpa; PFN_vkDestroyDevice destroy; };

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static struct inst insts[MAX_OBJ];
static struct pdev pdevs[MAX_OBJ * 4];
static struct dev devs[MAX_OBJ];

static struct inst *inst_of(VkInstance h) {
    for (int i = 0; i < MAX_OBJ; i++) if (insts[i].h == h && h) return &insts[i];
    return NULL;
}
static struct pdev *pdev_of(VkPhysicalDevice h) {
    for (int i = 0; i < MAX_OBJ * 4; i++) if (pdevs[i].h == h && h) return &pdevs[i];
    return NULL;
}
static struct dev *dev_of(VkDevice h) {
    for (int i = 0; i < MAX_OBJ; i++) if (devs[i].h == h && h) return &devs[i];
    return NULL;
}

static int node(const char *env, const char *def, int64_t *maj, int64_t *min) {
    const char *p = getenv(env);
    struct stat st;
    if (!p || !*p) p = def;
    if (stat(p, &st) != 0 || !S_ISCHR(st.st_mode)) return 0;
    *maj = major(st.st_rdev);
    *min = minor(st.st_rdev);
    return 1;
}

// Is this a device the layer may pair (by vendor)? Whether the driver has
// the extension itself is not asked through the chain: the loader lists a
// layer's extensions there too. fill() checks the driver's own answer.
static int wants(struct inst *in, VkPhysicalDevice pd) {
    VkPhysicalDeviceProperties p;
    in->props(pd, &p);
    const char *v = getenv("EIDOLON_VK_DRM_VENDOR");
    if (v && !strcmp(v, "any")) return 1;
    unsigned long want = v && *v ? strtoul(v, NULL, 16) : 0x5143;
    return p.vendorID == want;
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateInstance(const VkInstanceCreateInfo *ci,
        const VkAllocationCallbacks *a, VkInstance *out) {
    VkLayerInstanceCreateInfo *li = (VkLayerInstanceCreateInfo *)ci->pNext;
    while (li && !(li->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO && li->function == VK_LAYER_LINK_INFO))
        li = (VkLayerInstanceCreateInfo *)li->pNext;
    if (!li) return VK_ERROR_INITIALIZATION_FAILED;
    PFN_vkGetInstanceProcAddr gipa = li->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    li->u.pLayerInfo = li->u.pLayerInfo->pNext;
    PFN_vkCreateInstance create = (PFN_vkCreateInstance)gipa(VK_NULL_HANDLE, "vkCreateInstance");
    VkResult r = create(ci, a, out);
    if (r != VK_SUCCESS) return r;
    pthread_mutex_lock(&lock);
    struct inst *in = inst_of(VK_NULL_HANDLE);
    for (int i = 0; i < MAX_OBJ && !in; i++) if (!insts[i].h) in = &insts[i];
    if (in) {
        in->h = *out;
        in->gipa = gipa;
#define G(f, n) in->f = (void *)gipa(*out, n)
        G(destroy, "vkDestroyInstance");
        G(enum_pd, "vkEnumeratePhysicalDevices");
        G(enum_ext, "vkEnumerateDeviceExtensionProperties");
        G(props, "vkGetPhysicalDeviceProperties");
        G(props2, "vkGetPhysicalDeviceProperties2");
        G(props2khr, "vkGetPhysicalDeviceProperties2KHR");
#undef G
    }
    pthread_mutex_unlock(&lock);
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL DestroyInstance(VkInstance h, const VkAllocationCallbacks *a) {
    pthread_mutex_lock(&lock);
    struct inst *in = inst_of(h);
    PFN_vkDestroyInstance d = in ? in->destroy : NULL;
    if (in) {
        for (int i = 0; i < MAX_OBJ * 4; i++) if (pdevs[i].in == in) memset(&pdevs[i], 0, sizeof pdevs[i]);
        memset(in, 0, sizeof *in);
    }
    pthread_mutex_unlock(&lock);
    if (d) d(h, a);
}

static VKAPI_ATTR VkResult VKAPI_CALL EnumeratePhysicalDevices(VkInstance h, uint32_t *n, VkPhysicalDevice *out) {
    struct inst *in = inst_of(h);
    if (!in) return VK_ERROR_INITIALIZATION_FAILED;
    VkResult r = in->enum_pd(h, n, out);
    if (out && (r == VK_SUCCESS || r == VK_INCOMPLETE)) {
        pthread_mutex_lock(&lock);
        for (uint32_t i = 0; i < *n; i++) {
            if (pdev_of(out[i])) continue;
            for (int j = 0; j < MAX_OBJ * 4; j++)
                if (!pdevs[j].h) { pdevs[j].h = out[i]; pdevs[j].in = in; pdevs[j].act = wants(in, out[i]); break; }
        }
        pthread_mutex_unlock(&lock);
    }
    return r;
}

static VKAPI_ATTR VkResult VKAPI_CALL EnumerateDeviceExtensionProperties(VkPhysicalDevice pd,
        const char *layer, uint32_t *n, VkExtensionProperties *out) {
    static const VkExtensionProperties ours = { VK_EXT_PHYSICAL_DEVICE_DRM_EXTENSION_NAME,
                                                VK_EXT_PHYSICAL_DEVICE_DRM_SPEC_VERSION };
    struct pdev *p = pdev_of(pd);
    if (layer && !strcmp(layer, LAYER_NAME)) {
        if (!p || !p->act) { *n = 0; return VK_SUCCESS; }
        if (!out) { *n = 1; return VK_SUCCESS; }
        if (*n < 1) return VK_INCOMPLETE;
        out[0] = ours; *n = 1;
        return VK_SUCCESS;
    }
    if (!p) return VK_ERROR_INITIALIZATION_FAILED;
    if (layer || !p->act) return p->in->enum_ext(pd, layer, n, out);
    uint32_t have = 0;
    VkResult r = p->in->enum_ext(pd, NULL, &have, NULL);
    if (r != VK_SUCCESS) return r;
    // Already in the list (the driver's own, or added by the loader from
    // this layer's manifest): nothing to add.
    VkExtensionProperties *all = calloc(have ? have : 1, sizeof *all);
    if (!all) return VK_ERROR_OUT_OF_HOST_MEMORY;
    int listed = 0;
    if (p->in->enum_ext(pd, NULL, &have, all) == VK_SUCCESS)
        for (uint32_t i = 0; i < have; i++)
            if (!strcmp(all[i].extensionName, VK_EXT_PHYSICAL_DEVICE_DRM_EXTENSION_NAME)) listed = 1;
    free(all);
    if (listed) return p->in->enum_ext(pd, NULL, n, out);
    if (!out) { *n = have + 1; return VK_SUCCESS; }
    uint32_t room = *n;
    if (room <= have) {
        r = p->in->enum_ext(pd, NULL, n, out);
        return r == VK_SUCCESS ? VK_INCOMPLETE : r;
    }
    r = p->in->enum_ext(pd, NULL, &have, out);
    if (r != VK_SUCCESS) return r;
    out[have] = ours;
    *n = have + 1;
    return VK_SUCCESS;
}

static void fill(VkPhysicalDevice pd, VkPhysicalDeviceProperties2 *pp) {
    struct pdev *p = pdev_of(pd);
    if (!p || !p->act) return;
    for (VkBaseOutStructure *s = (VkBaseOutStructure *)pp->pNext; s; s = s->pNext) {
        if (s->sType != VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRM_PROPERTIES_EXT) continue;
        VkPhysicalDeviceDrmPropertiesEXT *d = (VkPhysicalDeviceDrmPropertiesEXT *)s;
        // The driver named its own DRM nodes: leave them.
        if (d->hasPrimary || d->hasRender) return;
        d->hasPrimary = node("EIDOLON_VK_DRM_PRIMARY", "/dev/dri/card0", &d->primaryMajor, &d->primaryMinor);
        d->hasRender = node("EIDOLON_VK_DRM_RENDER", "/dev/dri/renderD128", &d->renderMajor, &d->renderMinor);
    }
}
static VKAPI_ATTR void VKAPI_CALL GetPhysicalDeviceProperties2(VkPhysicalDevice pd, VkPhysicalDeviceProperties2 *pp) {
    struct pdev *p = pdev_of(pd);
    if (!p) return;
    (p->in->props2 ? p->in->props2 : p->in->props2khr)(pd, pp);
    fill(pd, pp);
}
static VKAPI_ATTR void VKAPI_CALL GetPhysicalDeviceProperties2KHR(VkPhysicalDevice pd, VkPhysicalDeviceProperties2 *pp) {
    struct pdev *p = pdev_of(pd);
    if (!p) return;
    (p->in->props2khr ? p->in->props2khr : p->in->props2)(pd, pp);
    fill(pd, pp);
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateDevice(VkPhysicalDevice pd, const VkDeviceCreateInfo *ci,
        const VkAllocationCallbacks *a, VkDevice *out) {
    VkLayerDeviceCreateInfo *li = (VkLayerDeviceCreateInfo *)ci->pNext;
    while (li && !(li->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO && li->function == VK_LAYER_LINK_INFO))
        li = (VkLayerDeviceCreateInfo *)li->pNext;
    if (!li) return VK_ERROR_INITIALIZATION_FAILED;
    PFN_vkGetInstanceProcAddr gipa = li->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    PFN_vkGetDeviceProcAddr gdpa = li->u.pLayerInfo->pfnNextGetDeviceProcAddr;
    li->u.pLayerInfo = li->u.pLayerInfo->pNext;
    struct pdev *p = pdev_of(pd);
    PFN_vkCreateDevice create = (PFN_vkCreateDevice)gipa(p ? p->in->h : VK_NULL_HANDLE, "vkCreateDevice");
    // The driver does not know the extension: take it out of the list.
    VkDeviceCreateInfo c = *ci;
    const char **names = NULL;
    if (p && p->act && ci->enabledExtensionCount) {
        names = calloc(ci->enabledExtensionCount, sizeof *names);
        if (!names) return VK_ERROR_OUT_OF_HOST_MEMORY;
        uint32_t k = 0;
        for (uint32_t i = 0; i < ci->enabledExtensionCount; i++)
            if (strcmp(ci->ppEnabledExtensionNames[i], VK_EXT_PHYSICAL_DEVICE_DRM_EXTENSION_NAME))
                names[k++] = ci->ppEnabledExtensionNames[i];
        c.enabledExtensionCount = k;
        c.ppEnabledExtensionNames = names;
    }
    VkResult r = create(pd, &c, a, out);
    free(names);
    if (r != VK_SUCCESS) return r;
    pthread_mutex_lock(&lock);
    for (int i = 0; i < MAX_OBJ; i++)
        if (!devs[i].h) {
            devs[i].h = *out;
            devs[i].gdpa = gdpa;
            devs[i].destroy = (PFN_vkDestroyDevice)gdpa(*out, "vkDestroyDevice");
            break;
        }
    pthread_mutex_unlock(&lock);
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL DestroyDevice(VkDevice h, const VkAllocationCallbacks *a) {
    pthread_mutex_lock(&lock);
    struct dev *d = dev_of(h);
    PFN_vkDestroyDevice f = d ? d->destroy : NULL;
    if (d) memset(d, 0, sizeof *d);
    pthread_mutex_unlock(&lock);
    if (f) f(h, a);
}

EXPORT VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL eidolon_GetDeviceProcAddr(VkDevice h, const char *name) {
    if (!strcmp(name, "vkGetDeviceProcAddr")) return (PFN_vkVoidFunction)eidolon_GetDeviceProcAddr;
    if (!strcmp(name, "vkDestroyDevice")) return (PFN_vkVoidFunction)DestroyDevice;
    struct dev *d = dev_of(h);
    return d ? d->gdpa(h, name) : NULL;
}

EXPORT VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL eidolon_GetInstanceProcAddr(VkInstance h, const char *name) {
#define F(n, f) if (!strcmp(name, n)) return (PFN_vkVoidFunction)f
    F("vkGetInstanceProcAddr", eidolon_GetInstanceProcAddr);
    F("vkGetDeviceProcAddr", eidolon_GetDeviceProcAddr);
    F("vkCreateInstance", CreateInstance);
    F("vkDestroyInstance", DestroyInstance);
    F("vkEnumeratePhysicalDevices", EnumeratePhysicalDevices);
    F("vkEnumerateDeviceExtensionProperties", EnumerateDeviceExtensionProperties);
    F("vkGetPhysicalDeviceProperties2", GetPhysicalDeviceProperties2);
    F("vkGetPhysicalDeviceProperties2KHR", GetPhysicalDeviceProperties2KHR);
    F("vkCreateDevice", CreateDevice);
    F("vkDestroyDevice", DestroyDevice);
#undef F
    struct inst *in = inst_of(h);
    return in ? in->gipa(h, name) : NULL;
}

EXPORT VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *v) {
    if (v->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    v->loaderLayerInterfaceVersion = 2;
    v->pfnGetInstanceProcAddr = eidolon_GetInstanceProcAddr;
    v->pfnGetDeviceProcAddr = eidolon_GetDeviceProcAddr;
    v->pfnGetPhysicalDeviceProcAddr = NULL;
    return VK_SUCCESS;
}
