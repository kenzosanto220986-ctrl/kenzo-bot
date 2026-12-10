// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import "./HopSwapper.sol";

/*
    FlashLiquidator — liquidations with zero capital and zero loan fees (Base).

    Plain words:
      Morpho Blue : we call morpho.liquidate(...). Morpho sends us the borrower's collateral FIRST,
                    then calls onMorphoLiquidate(), where we sell that collateral through the
                    route (hops) for the loan token, and Morpho pulls the repayment after we return.
                    No flash loan at all.
      Aave V3     : flash-borrow the debt token from Morpho Blue (0%) or Balancer V2 (0%),
                    call pool.liquidationCall(...), sell the collateral we receive, repay the loan.
      Moonwell    : same as Aave, with mToken.liquidateBorrow(...) then redeem the seized mTokens.
    In every case: if we don't end with at least `minProfit` more of the profit token than we
    started with, the whole transaction reverts (we only lose gas). Owner-only.
    Profits stay in the contract until the owner calls sweep(token), which can only pay the fixed `receiver`.
*/

struct MarketParams { address loanToken; address collateralToken; address oracle; address irm; uint256 lltv; }
interface IMorphoBlue {
    function liquidate(MarketParams memory marketParams, address borrower, uint256 seizedAssets, uint256 repaidShares, bytes calldata data)
        external returns (uint256, uint256);
    function flashLoan(address token, uint256 assets, bytes calldata data) external;
}
interface IBalancerVault {
    function flashLoan(address recipient, address[] calldata tokens, uint256[] calldata amounts, bytes calldata userData) external;
}
interface IAavePool {
    function liquidationCall(address collateralAsset, address debtAsset, address user, uint256 debtToCover, bool receiveAToken) external;
}
interface IMToken {
    function liquidateBorrow(address borrower, uint256 repayAmount, address mTokenCollateral) external returns (uint256);
    function redeem(uint256 redeemTokens) external returns (uint256);
    function underlying() external view returns (address);
    function balanceOf(address) external view returns (uint256);
}

contract FlashLiquidator is HopSwapper {
    uint8 public constant LENDER_MORPHO = 0;
    uint8 public constant LENDER_BALANCER = 1;
    uint8 private constant M_MORPHO_LIQ = 1;
    uint8 private constant M_FLASH = 2;
    uint8 private constant K_AAVE = 1;
    uint8 private constant K_MOONWELL = 2;

    address public immutable owner;
    address public immutable receiver;   // profits can ONLY ever be paid here (fixed at deploy, no setter)
    IMorphoBlue public immutable morpho;
    IBalancerVault public immutable balancer;
    IAavePool public immutable aave;

    // set only during a Morpho liquidation call
    address private _collToken;
    uint256 private _collBefore;

    event Swept(address indexed token, address indexed to, uint256 amount);
    event Liquidated(uint8 indexed protocol, address indexed borrower, address indexed profitToken, uint256 profit);
    error NotOwner();
    error ZeroReceiver();
    error NotProfitable(uint256 balanceAfter, uint256 required);
    error ProtocolError(uint256 code);
    error BadRoute();

    modifier onlyOwner() { if (msg.sender != owner) revert NotOwner(); _; }
    modifier idle() { require(_mode == 0, "busy"); _; }

    constructor(address _receiver, address _morpho, address _balancer, address _aave, address _poolManager, address _weth) HopSwapper(_poolManager, _weth) {
        if (_receiver == address(0)) revert ZeroReceiver();
        owner = msg.sender;
        receiver = _receiver;
        morpho = IMorphoBlue(_morpho);
        balancer = IBalancerVault(_balancer);
        aave = IAavePool(_aave);
    }

    // ================================================================ Morpho Blue
    /// Give exactly one of seizedAssets / repaidShares (the other = 0), like Morpho itself.
    function liquidateMorpho(MarketParams calldata mp, address borrower, uint256 seizedAssets, uint256 repaidShares,
                             Hop[] calldata hops, uint256 minProfit) external onlyOwner idle {
        if (hops.length == 0 || _out(hops) != mp.loanToken || hops[0].tokenIn != _in(mp.collateralToken, hops[0])) revert BadRoute();
        uint256 before = _bal(mp.loanToken);
        _mode = M_MORPHO_LIQ; _collToken = mp.collateralToken; _collBefore = _bal(mp.collateralToken);
        morpho.liquidate(mp, borrower, seizedAssets, repaidShares, abi.encode(mp.loanToken, hops));
        _mode = 0; _collToken = address(0); _collBefore = 0;
        _settle(1, borrower, mp.loanToken, before, minProfit);
    }

    /// Morpho has already sent us the seized collateral; sell it, then approve the repayment.
    function onMorphoLiquidate(uint256 repaidAssets, bytes calldata data) external {
        if (msg.sender != address(morpho) || _mode != M_MORPHO_LIQ) revert BadCallback();
        (address loanToken, Hop[] memory hops) = abi.decode(data, (address, Hop[]));
        uint256 seized = _bal(_collToken) - _collBefore;
        _route(hops, seized);
        _approve(loanToken, address(morpho), repaidAssets);
    }

    // ================================================================ Aave V3
    function liquidateAave(uint8 lender, address collateral, address debt, address user, uint256 debtToCover,
                           Hop[] calldata hops, uint256 minProfit) external onlyOwner idle {
        if (hops.length == 0 ? collateral != debt : (_out(hops) != debt || hops[0].tokenIn != _in(collateral, hops[0]))) revert BadRoute();
        uint256 before = _bal(debt);
        _flash(lender, debt, debtToCover, abi.encode(K_AAVE, abi.encode(collateral, debt, user, debtToCover), hops));
        _settle(2, user, debt, before, minProfit);
    }

    // ================================================================ Moonwell (Compound v2 style)
    function liquidateMoonwell(uint8 lender, address mDebt, address mCollateral, address borrower, uint256 repayAmount,
                               Hop[] calldata hops, uint256 minProfit) external onlyOwner idle {
        address debt = IMToken(mDebt).underlying(); address coll = IMToken(mCollateral).underlying();
        if (hops.length == 0 ? coll != debt : (_out(hops) != debt || hops[0].tokenIn != _in(coll, hops[0]))) revert BadRoute();
        uint256 before = _bal(debt);
        _flash(lender, debt, repayAmount, abi.encode(K_MOONWELL, abi.encode(mDebt, mCollateral, borrower, repayAmount), hops));
        _settle(3, borrower, debt, before, minProfit);
    }

    // ================================================================ flash loans (0% fee)
    function _flash(uint8 lender, address token, uint256 amount, bytes memory data) internal {
        _mode = M_FLASH;
        if (lender == LENDER_MORPHO) {
            morpho.flashLoan(token, amount, abi.encode(token, data));
        } else {
            address[] memory t = new address[](1); t[0] = token;
            uint256[] memory a = new uint256[](1); a[0] = amount;
            balancer.flashLoan(address(this), t, a, abi.encode(token, data));
        }
        _mode = 0;
    }

    function onMorphoFlashLoan(uint256 assets, bytes calldata data) external {
        if (msg.sender != address(morpho) || _mode != M_FLASH) revert BadCallback();
        (address token, bytes memory inner) = abi.decode(data, (address, bytes));
        _doLiquidation(inner);
        _approve(token, address(morpho), assets);                 // Morpho pulls it back
    }

    function receiveFlashLoan(address[] calldata tokens, uint256[] calldata amounts, uint256[] calldata fees, bytes calldata data) external {
        if (msg.sender != address(balancer) || _mode != M_FLASH) revert BadCallback();
        (, bytes memory inner) = abi.decode(data, (address, bytes));
        _doLiquidation(inner);
        _transfer(tokens[0], address(balancer), amounts[0] + fees[0]);
    }

    function _doLiquidation(bytes memory inner) internal {
        (uint8 kind, bytes memory args, Hop[] memory hops) = abi.decode(inner, (uint8, bytes, Hop[]));
        address collToken; uint256 collBefore;
        if (kind == K_AAVE) {
            (address collateral, address debt, address user, uint256 amt) = abi.decode(args, (address, address, address, uint256));
            collToken = collateral; collBefore = _bal(collateral);
            _approve(debt, address(aave), amt);
            aave.liquidationCall(collateral, debt, user, amt, false);
            _approve(debt, address(aave), 0);
        } else {
            (address mDebt, address mColl, address borrower, uint256 amt) = abi.decode(args, (address, address, address, uint256));
            address debt = IMToken(mDebt).underlying();
            collToken = IMToken(mColl).underlying(); collBefore = _bal(collToken);
            uint256 mBefore = IMToken(mColl).balanceOf(address(this));
            _approve(debt, mDebt, amt);
            uint256 err = IMToken(mDebt).liquidateBorrow(borrower, amt, mColl);
            if (err != 0) revert ProtocolError(err);              // Compound-style: error codes, not reverts
            _approve(debt, mDebt, 0);
            err = IMToken(mColl).redeem(IMToken(mColl).balanceOf(address(this)) - mBefore);
            if (err != 0) revert ProtocolError(1000 + err);
        }
        uint256 got = _bal(collToken) - collBefore;
        if (hops.length > 0) _route(hops, got);
    }

    // ================================================================ helpers
    function _settle(uint8 protocol, address borrower, address token, uint256 before, uint256 minProfit) internal {
        uint256 bal = _bal(token);
        if (bal < before + minProfit) revert NotProfitable(bal, before + minProfit);   // undo everything
        emit Liquidated(protocol, borrower, token, bal - before);
    }
    function _out(Hop[] calldata hops) internal view returns (address t) {
        t = hops[hops.length - 1].tokenOut; if (t == address(0)) t = address(weth);
    }
    function _in(address token, Hop calldata h) internal view returns (address) {
        return (token == address(weth) && h.kind == 3 && h.tokenIn == address(0)) ? address(0) : token;
    }

    /// Owner sweeps the whole balance of a token to the fixed receiver (the off-chain profit sweep calls this).
    function sweep(address token) external onlyOwner idle {
        uint256 b = _bal(token);
        _transfer(token, receiver, b);
        emit Swept(token, receiver, b);
    }
    /// Owner sweeps any native ETH held by the contract to the fixed receiver.
    function sweepETH() external onlyOwner idle {
        uint256 b = address(this).balance;
        (bool ok,) = receiver.call{value: b}("");
        require(ok, "eth send failed");
        emit Swept(address(0), receiver, b);
    }
}
