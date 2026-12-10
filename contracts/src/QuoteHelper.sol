// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import "./Hops.sol";

/// READ-ONLY helper used by the scanner through eth_call + state override
/// (it is never deployed). It quotes whole multi-hop routes by asking each pool
/// to simulate the swap and then reverting, like Uniswap's official Quoter.
contract QuoteHelper {
    address constant V4_QUOTER = 0x0d5e0F971ED27FBfF6c2837bf31316121532048D; // Base

    function quoteMany(Hop[][] calldata routes, uint256[] calldata amounts) external returns (uint256[] memory outs) {
        outs = new uint256[](routes.length);
        for (uint256 i; i < routes.length; i++) {
            // cap gas like a REAL tx (Base enforces a 2^24 = 16.7M per-tx gas cap). Some hooks/tokens
            // behave differently when given more gas than a real tx can have -> phantom gaps.
            try this.quoteRoute{gas: 15_000_000}(routes[i], amounts[i]) returns (uint256 o) { outs[i] = o; } catch { outs[i] = 0; }
        }
    }

    function quoteRoute(Hop[] calldata hops, uint256 amountIn) external returns (uint256 amt) {
        amt = amountIn;
        for (uint256 i; i < hops.length; i++) {
            amt = _quoteHop(hops[i], amt);
            if (amt == 0) return 0;
        }
    }

    function _quoteHop(Hop calldata h, uint256 amountIn) internal returns (uint256) {
        if (h.kind == 0) {
            (uint112 r0, uint112 r1,) = IV2Pair(h.pool).getReserves();
            bool zf = IV2Pair(h.pool).token0() == h.tokenIn;
            (uint256 rin, uint256 rout) = zf ? (uint256(r0), uint256(r1)) : (uint256(r1), uint256(r0));
            uint256 a = amountIn * (1e6 - h.fee);
            return a * rout / (rin * 1e6 + a);
        } else if (h.kind == 1) {
            bool zf = IV3Pool(h.pool).token0() == h.tokenIn;
            try IV3Pool(h.pool).swap(address(this), zf, int256(amountIn), zf ? HopLib.MIN_SQRT : HopLib.MAX_SQRT, "") {
                return 0; // should never succeed (callback reverts)
            } catch (bytes memory reason) {
                if (reason.length != 64) return 0;
                (bytes32 tag, uint256 out) = abi.decode(reason, (bytes32, uint256));
                return tag == keccak256("Q") ? out : 0;
            }
        } else if (h.kind == 2) {
            return ISolidlyPool(h.pool).getAmountOut(amountIn, h.tokenIn);
        } else {
            (address c0, address c1) = h.tokenIn < h.tokenOut ? (h.tokenIn, h.tokenOut) : (h.tokenOut, h.tokenIn);
            PoolKey memory key = PoolKey(c0, c1, h.fee, h.tickSpacing, h.hooks);
            try IV4Quoter(V4_QUOTER).quoteExactInputSingle(
                IV4Quoter.QuoteExactSingleParams(key, h.tokenIn == c0, uint128(amountIn), "")
            ) returns (uint256 out, uint256) { return out; } catch { return 0; }
        }
    }

    // V3-style callbacks: report the output amount by reverting (undoes the swap)
    function _cb(int256 a0, int256 a1) internal pure {
        uint256 out = uint256(-(a0 < 0 ? a0 : a1));
        bytes memory r = abi.encode(keccak256("Q"), out);
        assembly { revert(add(r, 32), mload(r)) }
    }
    function uniswapV3SwapCallback(int256 a0, int256 a1, bytes calldata) external pure { _cb(a0, a1); }
    function pancakeV3SwapCallback(int256 a0, int256 a1, bytes calldata) external pure { _cb(a0, a1); }
    function algebraSwapCallback(int256 a0, int256 a1, bytes calldata) external pure { _cb(a0, a1); }
}
