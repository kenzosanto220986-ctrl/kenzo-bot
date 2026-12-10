// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// One step of a route. Shared by the on-chain bot (FlashArbV2) and the
/// off-chain scanner's quote helper so both "speak" the same route format.
struct Hop {
    uint8 kind;        // 0 = Uniswap-V2-style pair, 1 = V3-style pool (Uni/Sushi/Pancake/Aerodrome CL), 2 = Aerodrome/Solidly v2 pool, 3 = Uniswap V4 pool
    address pool;      // pool / pair address (unused for V4)
    address tokenIn;   // for V4, address(0) = native ETH
    address tokenOut;  // for V4, address(0) = native ETH
    uint24 fee;        // V2: fee in millionths (3000 = 0.3%); V4: pool fee; otherwise unused
    int24 tickSpacing; // V4 only
    address hooks;     // V4 only
}

library HopLib {
    uint160 internal constant MIN_SQRT = 4295128739 + 1;
    uint160 internal constant MAX_SQRT = 1461446703485210103287273052203988822378723970342 - 1;
}

interface IV2Pair {
    function getReserves() external view returns (uint112, uint112, uint32);
    function token0() external view returns (address);
    function swap(uint256 a0, uint256 a1, address to, bytes calldata data) external;
}
interface IV3Pool {
    function swap(address recipient, bool zeroForOne, int256 amountSpecified, uint160 sqrtPriceLimitX96, bytes calldata data)
        external returns (int256, int256);
    function token0() external view returns (address);
}
interface ISolidlyPool {
    function getAmountOut(uint256 amountIn, address tokenIn) external view returns (uint256);
    function token0() external view returns (address);
    function swap(uint256 a0, uint256 a1, address to, bytes calldata data) external;
}
struct PoolKey {
    address currency0;
    address currency1;
    uint24 fee;
    int24 tickSpacing;
    address hooks;
}
interface IV4Quoter {
    struct QuoteExactSingleParams { PoolKey poolKey; bool zeroForOne; uint128 exactAmount; bytes hookData; }
    function quoteExactInputSingle(QuoteExactSingleParams memory params) external returns (uint256 amountOut, uint256 gasEstimate);
}
