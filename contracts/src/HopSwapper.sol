// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import "./Hops.sol";

/*
    HopSwapper — the swap engine of FlashArbV2, moved into a reusable base so the
    liquidator walks routes exactly the same way (same Hop format, same pool kinds:
    Uniswap V2-style, V3-style incl. Pancake / Aerodrome CL, Aerodrome v2, Uniswap V4).
    Code is identical to FlashArbV2._swap / callbacks; only the "are we busy" guard is generic.
*/
interface IERC20 {
    function balanceOf(address) external view returns (uint256);
    function approve(address, uint256) external returns (bool);
    function transfer(address, uint256) external returns (bool);
}
interface IWETH is IERC20 { function deposit() external payable; function withdraw(uint256) external; }
interface IPoolManager {
    struct SwapParams { bool zeroForOne; int256 amountSpecified; uint160 sqrtPriceLimitX96; }
    function unlock(bytes calldata data) external returns (bytes memory);
    function swap(PoolKey memory key, SwapParams memory params, bytes calldata hookData) external returns (int256 delta);
    function sync(address currency) external;
    function settle() external payable returns (uint256);
    function take(address currency, address to, uint256 amount) external;
}

abstract contract HopSwapper {
    IPoolManager public immutable poolManager;
    IWETH public immutable weth;

    uint8 internal _mode;            // 0 = idle; anything else = inside one of our own owner calls
    address private _activePool;     // the V3 pool we're currently swapping in
    address private _activeTokenIn;

    error BadCallback();

    constructor(address _poolManager, address _weth) { poolManager = IPoolManager(_poolManager); weth = IWETH(_weth); }

    receive() external payable {} // native ETH from WETH.withdraw / V4 take

    function _route(Hop[] memory hops, uint256 amountIn) internal returns (uint256 amt) {
        amt = amountIn;
        for (uint256 i; i < hops.length; i++) amt = _swap(hops[i], amt);
    }

    function _swap(Hop memory h, uint256 amountIn) internal returns (uint256 out) {
        if (h.kind == 0) {                      // Uniswap V2-style pair
            (uint112 r0, uint112 r1,) = IV2Pair(h.pool).getReserves();
            bool zf = IV2Pair(h.pool).token0() == h.tokenIn;
            (uint256 rin, uint256 rout) = zf ? (uint256(r0), uint256(r1)) : (uint256(r1), uint256(r0));
            uint256 a = amountIn * (1e6 - h.fee);
            out = a * rout / (rin * 1e6 + a);
            _transfer(h.tokenIn, h.pool, amountIn);
            IV2Pair(h.pool).swap(zf ? 0 : out, zf ? out : 0, address(this), "");
        } else if (h.kind == 1) {               // V3-style pool, pay inside the callback
            bool zf = IV3Pool(h.pool).token0() == h.tokenIn;
            _activePool = h.pool; _activeTokenIn = h.tokenIn;
            (int256 d0, int256 d1) = IV3Pool(h.pool).swap(address(this), zf, int256(amountIn), zf ? HopLib.MIN_SQRT : HopLib.MAX_SQRT, "");
            _activePool = address(0);
            out = uint256(-(zf ? d1 : d0));
        } else if (h.kind == 2) {               // Aerodrome / Solidly v2 pool
            out = ISolidlyPool(h.pool).getAmountOut(amountIn, h.tokenIn);
            bool zf = ISolidlyPool(h.pool).token0() == h.tokenIn;
            _transfer(h.tokenIn, h.pool, amountIn);
            ISolidlyPool(h.pool).swap(zf ? 0 : out, zf ? out : 0, address(this), "");
        } else {                                // Uniswap V4 pool via PoolManager
            if (h.tokenIn == address(0)) weth.withdraw(amountIn);
            out = abi.decode(poolManager.unlock(abi.encode(h, amountIn)), (uint256));
            if (h.tokenOut == address(0)) weth.deposit{value: out}();
        }
    }

    function _v3cb(int256 d0, int256 d1) internal {
        if (msg.sender != _activePool || _activePool == address(0)) revert BadCallback();
        _transfer(_activeTokenIn, msg.sender, uint256(d0 > 0 ? d0 : d1));
    }
    function uniswapV3SwapCallback(int256 d0, int256 d1, bytes calldata) external { _v3cb(d0, d1); }
    function pancakeV3SwapCallback(int256 d0, int256 d1, bytes calldata) external { _v3cb(d0, d1); }
    function algebraSwapCallback(int256 d0, int256 d1, bytes calldata) external { _v3cb(d0, d1); }

    function unlockCallback(bytes calldata data) external returns (bytes memory) {
        if (msg.sender != address(poolManager) || _mode == 0) revert BadCallback();
        (Hop memory h, uint256 amountIn) = abi.decode(data, (Hop, uint256));
        (address c0, address c1) = h.tokenIn < h.tokenOut ? (h.tokenIn, h.tokenOut) : (h.tokenOut, h.tokenIn);
        bool zf = h.tokenIn == c0;
        int256 delta = poolManager.swap(
            PoolKey(c0, c1, h.fee, h.tickSpacing, h.hooks),
            IPoolManager.SwapParams(zf, -int256(amountIn), zf ? HopLib.MIN_SQRT : HopLib.MAX_SQRT),
            ""
        );
        int128 a0 = int128(delta >> 128); int128 a1 = int128(delta);
        uint256 owe = uint256(uint128(-(zf ? a0 : a1)));
        uint256 got = uint256(uint128(zf ? a1 : a0));
        if (h.tokenIn == address(0)) {
            poolManager.settle{value: owe}();
        } else {
            poolManager.sync(h.tokenIn);
            _transfer(h.tokenIn, address(poolManager), owe);
            poolManager.settle();
        }
        poolManager.take(h.tokenOut, address(this), got);
        return abi.encode(got);
    }

    function _transfer(address token, address to, uint256 amt) internal {
        (bool ok, bytes memory r) = token.call(abi.encodeWithSelector(IERC20.transfer.selector, to, amt));
        require(ok && (r.length == 0 || abi.decode(r, (bool))), "transfer failed");
    }
    function _approve(address token, address spender, uint256 amt) internal {
        (bool ok,) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, 0));
        (bool ok2, bytes memory r) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, amt));
        require(ok && ok2 && (r.length == 0 || abi.decode(r, (bool))), "approve failed");
    }
    function _bal(address token) internal view returns (uint256) { return IERC20(token).balanceOf(address(this)); }
}
