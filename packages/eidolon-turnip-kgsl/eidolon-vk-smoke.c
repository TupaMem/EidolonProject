// eidolon-vk-smoke: does the Vulkan GPU actually run work, not only show up in
// vulkaninfo? No window and no shaders: on the first device (or the one
// whose name contains EIDOLON_VK_DEVICE) it clears an image on the GPU, copies
// it to memory the CPU can read and checks every pixel, then times
// vkCmdFillBuffer over a large buffer. Exit 0 when all of it matches.
// Generic: works on any Vulkan driver.
//   eidolon-vk-smoke [MiB]     (default 256 MiB for the fill test)
#define _POSIX_C_SOURCE 199309L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <vulkan/vulkan.h>

#define CHECK(x) do { VkResult r_ = (x); if (r_ != VK_SUCCESS) { \
    fprintf(stderr, "eidolon-vk-smoke: %s failed: %d\n", #x, (int)r_); exit(1); } } while (0)

static uint32_t find_mem(VkPhysicalDevice pd, uint32_t bits, VkMemoryPropertyFlags want) {
    VkPhysicalDeviceMemoryProperties mp;
    vkGetPhysicalDeviceMemoryProperties(pd, &mp);
    for (uint32_t i = 0; i < mp.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & want) == want)
            return i;
    fprintf(stderr, "eidolon-vk-smoke: no memory type 0x%x for 0x%x\n", (unsigned)want, (unsigned)bits);
    exit(1);
}

static double now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

int main(int argc, char **argv) {
    VkDeviceSize fill_mib = argc > 1 ? strtoull(argv[1], NULL, 10) : 256;
    if (fill_mib == 0 || fill_mib > 4096) { fprintf(stderr, "usage: eidolon-vk-smoke [MiB 1..4096]\n"); return 2; }

    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .pApplicationName = "eidolon-vk-smoke", .apiVersion = VK_API_VERSION_1_1 };
    VkInstanceCreateInfo ici = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
    VkInstance inst;
    CHECK(vkCreateInstance(&ici, NULL, &inst));

    uint32_t n = 0;
    CHECK(vkEnumeratePhysicalDevices(inst, &n, NULL));
    if (!n) { fprintf(stderr, "eidolon-vk-smoke: no Vulkan device\n"); return 1; }
    VkPhysicalDevice *pds = calloc(n, sizeof *pds);
    CHECK(vkEnumeratePhysicalDevices(inst, &n, pds));
    const char *want = getenv("EIDOLON_VK_DEVICE");
    VkPhysicalDevice pd = VK_NULL_HANDLE;
    VkPhysicalDeviceProperties props;
    for (uint32_t i = 0; i < n; i++) {
        vkGetPhysicalDeviceProperties(pds[i], &props);
        if (!want || strstr(props.deviceName, want)) { pd = pds[i]; break; }
    }
    if (!pd) { fprintf(stderr, "eidolon-vk-smoke: no device named like %s\n", want); return 1; }
    vkGetPhysicalDeviceProperties(pd, &props);
    printf("device: %s (driver %u.%u.%u)\n", props.deviceName,
           VK_VERSION_MAJOR(props.driverVersion), VK_VERSION_MINOR(props.driverVersion),
           VK_VERSION_PATCH(props.driverVersion));

    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &nq, NULL);
    VkQueueFamilyProperties *qf = calloc(nq, sizeof *qf);
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &nq, qf);
    uint32_t q = UINT32_MAX;
    for (uint32_t i = 0; i < nq; i++)
        if (qf[i].queueFlags & VK_QUEUE_GRAPHICS_BIT) { q = i; break; }
    if (q == UINT32_MAX) { fprintf(stderr, "eidolon-vk-smoke: no graphics queue\n"); return 1; }
    int timestamps = qf[q].timestampValidBits > 0 && props.limits.timestampComputeAndGraphics;

    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = q, .queueCount = 1, .pQueuePriorities = &prio };
    VkDeviceCreateInfo dci = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1, .pQueueCreateInfos = &qci };
    VkDevice dev;
    CHECK(vkCreateDevice(pd, &dci, NULL, &dev));
    VkQueue queue;
    vkGetDeviceQueue(dev, q, 0, &queue);

    // 1. Clear a 512x512 RGBA image on the GPU and read it back.
    const uint32_t W = 512, H = 512;
    VkImageCreateInfo ii = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D,
        .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = { W, H, 1 }, .mipLevels = 1, .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED };
    VkImage img;
    CHECK(vkCreateImage(dev, &ii, NULL, &img));
    VkMemoryRequirements mr;
    vkGetImageMemoryRequirements(dev, img, &mr);
    VkMemoryAllocateInfo mai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = mr.size,
        .memoryTypeIndex = find_mem(pd, mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) };
    VkDeviceMemory img_mem;
    CHECK(vkAllocateMemory(dev, &mai, NULL, &img_mem));
    CHECK(vkBindImageMemory(dev, img, img_mem, 0));

    VkDeviceSize read_size = (VkDeviceSize)W * H * 4;
    VkDeviceSize fill_size = fill_mib << 20;
    VkBufferCreateInfo bi = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = read_size,
        .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT };
    VkBuffer rbuf;
    CHECK(vkCreateBuffer(dev, &bi, NULL, &rbuf));
    vkGetBufferMemoryRequirements(dev, rbuf, &mr);
    mai.allocationSize = mr.size;
    mai.memoryTypeIndex = find_mem(pd, mr.memoryTypeBits,
        VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    VkDeviceMemory rmem;
    CHECK(vkAllocateMemory(dev, &mai, NULL, &rmem));
    CHECK(vkBindBufferMemory(dev, rbuf, rmem, 0));

    bi.size = fill_size;
    VkBuffer fbuf;
    CHECK(vkCreateBuffer(dev, &bi, NULL, &fbuf));
    vkGetBufferMemoryRequirements(dev, fbuf, &mr);
    mai.allocationSize = mr.size;
    mai.memoryTypeIndex = find_mem(pd, mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
    VkDeviceMemory fmem;
    CHECK(vkAllocateMemory(dev, &mai, NULL, &fmem));
    CHECK(vkBindBufferMemory(dev, fbuf, fmem, 0));

    VkQueryPool qp = VK_NULL_HANDLE;
    if (timestamps) {
        VkQueryPoolCreateInfo qpi = { .sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO,
            .queryType = VK_QUERY_TYPE_TIMESTAMP, .queryCount = 2 };
        CHECK(vkCreateQueryPool(dev, &qpi, NULL, &qp));
    }

    VkCommandPoolCreateInfo cpi = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .queueFamilyIndex = q };
    VkCommandPool pool;
    CHECK(vkCreateCommandPool(dev, &cpi, NULL, &pool));
    VkCommandBufferAllocateInfo cai = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = pool, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    VkCommandBuffer cb;
    CHECK(vkAllocateCommandBuffers(dev, &cai, &cb));
    VkCommandBufferBeginInfo cbi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
        .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT };
    CHECK(vkBeginCommandBuffer(cb, &cbi));

    VkImageSubresourceRange range = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 };
    VkImageMemoryBarrier b = { .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = 0, .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED, .newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .image = img, .subresourceRange = range };
    vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0,
                         0, NULL, 0, NULL, 1, &b);
    VkClearColorValue color = { .float32 = { 1.0f, 0.5f, 0.0f, 1.0f } };  // orange
    vkCmdClearColorImage(cb, img, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, &color, 1, &range);
    b.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
    b.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
    b.oldLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
    b.newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
    vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0,
                         0, NULL, 0, NULL, 1, &b);
    VkBufferImageCopy copy = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
        .imageExtent = { W, H, 1 } };
    vkCmdCopyImageToBuffer(cb, img, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, rbuf, 1, &copy);

    // 2. Fill a large device buffer, timed by the GPU when it can.
    if (qp) {
        vkCmdResetQueryPool(cb, qp, 0, 2);
        vkCmdWriteTimestamp(cb, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, qp, 0);
    }
    vkCmdFillBuffer(cb, fbuf, 0, VK_WHOLE_SIZE, 0x0D0D0D0Du);
    if (qp) vkCmdWriteTimestamp(cb, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, qp, 1);
    VkMemoryBarrier hb = { .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT, .dstAccessMask = VK_ACCESS_HOST_READ_BIT };
    vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0,
                         1, &hb, 0, NULL, 0, NULL);
    CHECK(vkEndCommandBuffer(cb));

    VkFenceCreateInfo fci = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    VkFence fence;
    CHECK(vkCreateFence(dev, &fci, NULL, &fence));
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb };
    double t0 = now_ms();
    CHECK(vkQueueSubmit(queue, 1, &si, fence));
    CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, 10ull * 1000 * 1000 * 1000));
    double t1 = now_ms();

    uint8_t *px;
    CHECK(vkMapMemory(dev, rmem, 0, read_size, 0, (void **)&px));
    uint32_t bad = 0;
    for (VkDeviceSize i = 0; i < read_size; i += 4) {
        // 0.5 in UNORM8 rounds to 127 or 128 depending on the driver.
        if (px[i] != 255 || (px[i + 1] != 127 && px[i + 1] != 128) || px[i + 2] != 0 || px[i + 3] != 255) bad++;
    }
    printf("clear %ux%u and read back: %s (first pixel %u %u %u %u, %u wrong)\n", W, H,
           bad ? "WRONG" : "ok", px[0], px[1], px[2], px[3], bad);
    vkUnmapMemory(dev, rmem);

    if (qp) {
        uint64_t ts[2];
        CHECK(vkGetQueryPoolResults(dev, qp, 0, 2, sizeof ts, ts, sizeof ts[0],
                                    VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT));
        double ms = (double)(ts[1] - ts[0]) * props.limits.timestampPeriod / 1e6;
        printf("fill %llu MiB on the GPU: %.2f ms (%.1f GB/s)\n", (unsigned long long)fill_mib, ms,
               ms > 0 ? (double)fill_size / ms / 1e6 : 0.0);
    }
    printf("whole submit, as the CPU saw it: %.2f ms\n", t1 - t0);

    vkDestroyFence(dev, fence, NULL);
    vkDestroyCommandPool(dev, pool, NULL);
    if (qp) vkDestroyQueryPool(dev, qp, NULL);
    vkDestroyBuffer(dev, fbuf, NULL); vkFreeMemory(dev, fmem, NULL);
    vkDestroyBuffer(dev, rbuf, NULL); vkFreeMemory(dev, rmem, NULL);
    vkDestroyImage(dev, img, NULL); vkFreeMemory(dev, img_mem, NULL);
    vkDestroyDevice(dev, NULL);
    vkDestroyInstance(inst, NULL);
    return bad ? 1 : 0;
}
