#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <type_traits>

namespace pallet {

// Single-producer/single-consumer ring. The producer never overwrites an
// element still visible to the consumer; a full ring rejects the new item so
// the caller can count it as a dropped frame.
template <typename T, std::size_t N>
class SpscRing {
    static_assert(N >= 2, "ring needs at least two slots");
    static_assert(std::is_trivially_copyable_v<T>, "ring item must be trivially copyable");

  public:
    SpscRing() : items_{} {}

    bool push(const T& item) {
        const std::size_t head = head_.load(std::memory_order_relaxed);
        const std::size_t next = (head + 1) % N;
        if (next == tail_.load(std::memory_order_acquire)) {
            return false;
        }
        items_[head] = item;
        head_.store(next, std::memory_order_release);
        return true;
    }

    bool pop(T& item) {
        const std::size_t tail = tail_.load(std::memory_order_relaxed);
        if (tail == head_.load(std::memory_order_acquire)) {
            return false;
        }
        item = items_[tail];
        tail_.store((tail + 1) % N, std::memory_order_release);
        return true;
    }

    std::size_t depth() const {
        const std::size_t head = head_.load(std::memory_order_acquire);
        const std::size_t tail = tail_.load(std::memory_order_acquire);
        return (head + N - tail) % N;
    }

    bool empty() const { return depth() == 0; }

  private:
    std::array<T, N> items_;
    alignas(64) std::atomic<std::size_t> head_{0};
    alignas(64) std::atomic<std::size_t> tail_{0};
};

}  // namespace pallet
