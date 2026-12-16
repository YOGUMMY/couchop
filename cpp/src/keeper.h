// Keep WARP connected in proxy mode and catch its silent leaks.
#pragma once
#include "common.h"

namespace ch {

constexpr double kKeeperTickSeconds = 15.0;
constexpr double kKeeperLeakCheckSeconds = 20.0;
constexpr double kKeeperRepairGapSeconds = 120.0;

void KeeperLoop(HANDLE stopEvent);

}  // namespace ch
