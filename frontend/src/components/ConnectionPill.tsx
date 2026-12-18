// Removed as a separate display (Teji 2026-12-18 11:21): pehle
// header pill + bottom pill + error banner teen jagah connection
// status bolte the aur alag-alag flip hote the — screen fluctuate
// karta tha, header buttons shift hote the. Ab ek hi state machine
// (api/connection.ts) aur ek hi display pill hai: OnlineLight.
// Ye file sirf purane import ke liye re-export hai; naya code
// OnlineLight use kare.
export { default } from "./OnlineLight";
