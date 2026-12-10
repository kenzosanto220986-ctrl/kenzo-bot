// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import "./Hops.sol";

/*
    FlashArbV2 — 0%-fee flash-loan arbitrage, 2- or 3-step (any number of steps) routes.

    Plain words:
      1. Owner calls execute(lender, token, amount, hops, minProfit).
      2. We borrow `token` for ONE transaction from Morpho Blue (0% fee) or the
         Balancer V2 Vault (0% fee today).
      3. We walk the route: token -> X -> (Y ->) token, swapping directly in the
         pools (Uniswap V2-style, V3-style incl. PancakeSwap & Aerodrome CL,
         Aerodrome v2, and Uniswap V4 via the PoolManager).
      4. We repay exactly what we borrowed (no fee). If we don't end up with at
         least `minProfit` extra, the whole transaction reverts = nothing happened.

    Talks to pools directly (no routers) to save gas. Written from scratch.
*/

interface IERC20 {
    function balanceOf(address) external view returns (uint256);
    function approve(address, uint256) external returns (bool);
    function transfer(address, uint256) external returns (bool);
}
interface IWETH is IERC20 { function deposit() external payable; function withdraw(uint256) external; }
interface IMorpho { function flashLoan(address token, uint256 assets, bytes calldata data) external; }
interface IBalancerVault {
    function flashLoan(address recipient, address[] calldata tokens, uint256[] calldata amounts, bytes calldata userData) external;
}
interface IPoolManager {
    struct SwapParams { bool zeroForOne; int256 amountSpecified; uint160 sqrtPriceLimitX96; }
    function unlock(bytes calldata data) external returns (bytes memory);
    function swap(PoolKey memory key, SwapParams memory params, bytes calldata hookData) external returns (int256 delta);
    function sync(address currency) external;
    function settle() external payable returns (uint256);
    function take(address currency, address to, uint256 amount) external;
}

contract FlashArbV2 {
    uint8 public constant LENDER_MORPHO = 0;
    uint8 public constant LENDER_BALANCER = 1;

    address public immutable owner;
    address public immutable receiver;   // profits can ONLY ever be paid here (fixed at deploy, no setter)
    IMorpho public immutable morpho;
    IBalancerVault public immutable balancer;
    IPoolManager public immutable poolManager;
    IWETH public immutable weth;

    // guards for callbacks (only valid during our own execute())
    uint8 private _inFlash;          // 1 while we're waiting for a lender callback
    address private _activePool;     // the V3 pool we're currently swapping in
    address private _activeTokenIn;

    event Swept(address indexed token, address indexed to, uint256 amount);
    event Arb(address indexed token, uint256 borrowed, uint256 profit, uint8 lender, uint256 steps);
    error NotOwner();
    error ZeroReceiver();
    error BadCallback();
    error NotProfitable(uint256 balanceAfter, uint256 required);

    modifier onlyOwner() { if (msg.sender != owner) revert NotOwner(); _; }

    constructor(address _receiver, address _morpho, address _balancer, address _poolManager, address _weth) {
        if (_receiver == address(0)) revert ZeroReceiver();
        owner = msg.sender;
        receiver = _receiver;
        morpho = IMorpho(_morpho);
        balancer = IBalancerVault(_balancer);
        poolManager = IPoolManager(_poolManager);
        weth = IWETH(_weth);
    }

    receive() external payable {} // native ETH from WETH.withdraw / V4 take

    // ------------------------------------------------------------------ entry
    function execute(uint8 lender, address token, uint256 amount, Hop[] calldata hops, uint256 minProfit) external onlyOwner {
        bytes memory data = abi.encode(token, amount, hops, minProfit);
        _inFlash = 1;
        if (lender == LENDER_MORPHO) {
            morpho.flashLoan(token, amount, data);
        } else {
            address[] memory t = new address[](1); t[0] = token;
            uint256[] memory a = new uint256[](1); a[0] = amount;
            balancer.flashLoan(address(this), t, a, data);
        }
        _inFlash = 0;
    }

    // ------------------------------------------------------- lender callbacks
    /// Morpho Blue: pulls `assets` back with transferFrom after this returns (so we approve).
    function onMorphoFlashLoan(uint256 assets, bytes calldata data) external {
        if (msg.sender != address(morpho) || _inFlash != 1) revert BadCallback();
        (address token,,,) = abi.decode(data, (address, uint256, Hop[], uint256));
        _run(data, 0, LENDER_MORPHO);
        _approve(token, address(morpho), assets);
    }

    /// Balancer V2: we must transfer amount + fee back before returning (fee is 0 today).
    function receiveFlashLoan(address[] calldata tokens, uint256[] calldata amounts, uint256[] calldata fees, bytes calldata data) external {
        if (msg.sender != address(balancer) || _inFlash != 1) revert BadCallback();
        _run(data, fees[0], LENDER_BALANCER);
        _transfer(tokens[0], address(balancer), amounts[0] + fees[0]);
    }

    function _run(bytes calldata data, uint256 fee, uint8 lender) internal {
        (address token, uint256 amount, Hop[] memory hops, uint256 minProfit) = abi.decode(data, (address, uint256, Hop[], uint256));
        uint256 before = IERC20(token).balanceOf(address(this)) - amount; // earlier profits held here
        uint256 amt = amount;
        for (uint256 i; i < hops.length; i++) amt = _swap(hops[i], amt);
        uint256 bal = IERC20(token).balanceOf(address(this));
        uint256 required = before + amount + fee + minProfit;
        if (bal < required) revert NotProfitable(bal, required);   // undo everything
        emit Arb(token, amount, bal - before - amount - fee, lender, hops.length);
    }

    // -------------------------------------------------------------- swapping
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
            if (h.tokenIn == address(0)) weth.withdraw(amountIn);       // pay with native ETH
            out = abi.decode(poolManager.unlock(abi.encode(h, amountIn)), (uint256));
            if (h.tokenOut == address(0)) weth.deposit{value: out}();   // keep holding WETH
        }
    }

    function _v3cb(int256 d0, int256 d1) internal {
        if (msg.sender != _activePool || _activePool == address(0)) revert BadCallback();
        _transfer(_activeTokenIn, msg.sender, uint256(d0 > 0 ? d0 : d1));
    }
    function uniswapV3SwapCallback(int256 d0, int256 d1, bytes calldata) external { _v3cb(d0, d1); }
    function pancakeV3SwapCallback(int256 d0, int256 d1, bytes calldata) external { _v3cb(d0, d1); }
    function algebraSwapCallback(int256 d0, int256 d1, bytes calldata) external { _v3cb(d0, d1); }

    /// Uniswap V4: runs inside PoolManager.unlock — swap, pay what we owe, take what we're owed.
    function unlockCallback(bytes calldata data) external returns (bytes memory) {
        if (msg.sender != address(poolManager) || _inFlash != 1) revert BadCallback();
        (Hop memory h, uint256 amountIn) = abi.decode(data, (Hop, uint256));
        (address c0, address c1) = h.tokenIn < h.tokenOut ? (h.tokenIn, h.tokenOut) : (h.tokenOut, h.tokenIn);
        bool zf = h.tokenIn == c0;
        int256 delta = poolManager.swap(
            PoolKey(c0, c1, h.fee, h.tickSpacing, h.hooks),
            IPoolManager.SwapParams(zf, -int256(amountIn), zf ? HopLib.MIN_SQRT : HopLib.MAX_SQRT), // negative = exact input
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

    // --------------------------------------------------------------- helpers
    function _transfer(address token, address to, uint256 amt) internal {
        (bool ok, bytes memory r) = token.call(abi.encodeWithSelector(IERC20.transfer.selector, to, amt));
        require(ok && (r.length == 0 || abi.decode(r, (bool))), "transfer failed");
    }
    function _approve(address token, address spender, uint256 amt) internal {
        (bool ok,) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, 0));
        (bool ok2, bytes memory r) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, amt));
        require(ok && ok2 && (r.length == 0 || abi.decode(r, (bool))), "approve failed");
    }

    /// Owner sweeps the whole balance of a token to the fixed receiver. Nobody can choose another destination.
    function sweep(address token) external onlyOwner {
        if (_inFlash != 0) revert BadCallback();
        uint256 b = IERC20(token).balanceOf(address(this));
        _transfer(token, receiver, b);
        emit Swept(token, receiver, b);
    }
    /// Owner sweeps any native ETH held by the contract to the fixed receiver.
    function sweepETH() external onlyOwner {
        if (_inFlash != 0) revert BadCallback();
        uint256 b = address(this).balance;
        (bool ok,) = receiver.call{value: b}("");
        require(ok, "eth send failed");
        emit Swept(address(0), receiver, b);
    }
}
