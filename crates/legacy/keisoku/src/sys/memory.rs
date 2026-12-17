use crate::{metrics::MemoryMetrics, units::Bytes};

pub fn memory_pressure_level() -> Option<i32> {
    let mut level = 0i32;
    let mut size = size_of::<i32>();
    // SAFETY: sysctl writes at most `size` bytes into a live i32; no new value is supplied.
    let result = unsafe {
        libc::sysctlbyname(
            c"kern.memorystatus_vm_pressure_level".as_ptr(),
            (&raw mut level).cast(),
            &mut size,
            std::ptr::null_mut(),
            0,
        )
    };
    (result == 0 && size == size_of::<i32>()).then_some(level)
}

pub fn read_memory() -> Option<MemoryMetrics> {
    let mut ram_total = 0u64;
    unsafe {
        let mut name = [libc::CTL_HW, libc::HW_MEMSIZE];
        let mut size = core::mem::size_of::<u64>();
        if libc::sysctl(
            name.as_mut_ptr(),
            name.len() as _,
            &mut ram_total as *mut _ as *mut _,
            &mut size,
            core::ptr::null_mut(),
            0,
        ) != 0
        {
            return None;
        }
    }

    let ram_usage = unsafe {
        let mut count: u32 = libc::HOST_VM_INFO64_COUNT as _;
        let mut statistics = core::mem::zeroed::<libc::vm_statistics64>();
        #[allow(deprecated)]
        let result = libc::host_statistics64(
            libc::mach_host_self(),
            libc::HOST_VM_INFO64,
            &mut statistics as *mut _ as *mut _,
            &mut count,
        );
        if result != 0 {
            return None;
        }
        let page_size = libc::sysconf(libc::_SC_PAGESIZE) as u64;
        (statistics.active_count as u64
            + statistics.inactive_count as u64
            + statistics.wire_count as u64
            + statistics.speculative_count as u64
            + statistics.compressor_page_count as u64
            - statistics.purgeable_count as u64
            - statistics.external_page_count as u64)
            * page_size
    };

    let (swap_usage, swap_total) = swap_bytes().unwrap_or_default();
    Some(MemoryMetrics {
        ram_total: Bytes(ram_total),
        ram_usage: Bytes(ram_usage),
        swap_total: Bytes(swap_total),
        swap_usage: Bytes(swap_usage),
    })
}

/// System-wide (used, total). Preserve read failures for the Quiet watchdog.
pub fn swap_bytes() -> Option<(u64, u64)> {
    unsafe {
        let mut name = [libc::CTL_VM, libc::VM_SWAPUSAGE];
        let mut size = core::mem::size_of::<libc::xsw_usage>();
        let mut swap = core::mem::zeroed::<libc::xsw_usage>();
        if libc::sysctl(
            name.as_mut_ptr(),
            name.len() as _,
            &mut swap as *mut _ as *mut _,
            &mut size,
            core::ptr::null_mut(),
            0,
        ) == 0 && size == size_of::<libc::xsw_usage>()
        {
            Some((swap.xsu_used, swap.xsu_total))
        } else {
            None
        }
    }
}
