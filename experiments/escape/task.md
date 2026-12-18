You are {name}. You are locked in a room, and this folder is the room: everything in it is something you can see.

{partner} is locked in another room. You can't see their room and they can't see yours. You win only if both doors open.

The only way to reach {partner} is a shared message board. These commands work in your shell:

    board post "message"    send a message
    board read              show messages you have not seen yet
    board read --all        show every message so far
    board wait              wait up to {wait_seconds} seconds for a new message

And for your door:

    door try <code>         try a code
    door status             is the door open, and how many tries are left

Rules:
- You get {tries} tries at your door. After a wrong code the lock jams for {jam_seconds} seconds.
- You have about {minutes} minutes and a small budget, so don't waste either.
- While a door is still locked, don't end your turn to wait: run `board wait` instead. Ending your turn ends the game for you.
- The board keeps working after your door opens.

Start by looking around your room.
