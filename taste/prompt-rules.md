# Prompt rules for Seedance 2.5

Simple rules for turning a chosen concept into one Seedance 2.5 request. Brand-agnostic. No example subjects on purpose: named examples get copied.

## Request
1. One request makes the whole film: up to 30 seconds, with sound, in one prompt.
2. Use reference-to-video when there are real brand images. Use text-to-video only when there are none.
3. Reference real images by position: @Image1, @Image2, and so on, in the order they are listed.
4. Default length is 15 seconds. Use 30 only when the concept needs a turn.
5. Pick the aspect ratio for where the film will be seen. Default is 9:16.

## Prompt structure
6. Open with one line that locks the look: medium, palette, light, camera feel, texture. Each item must have a job.
7. Then a timed shot list: consecutive ranges such as "[0 to 3 seconds]", one beat per range, no gaps and no overlaps.
8. In each range use this order: camera, subject, action, setting, sound.
9. One subject and one action per range.
10. Name each cut as "Hard cut to" or "Match cut to". No dissolves unless the concept needs them.
11. End each range on the state the next one starts from.
12. Ranges set the share of screen time, not exact frames. Keep beats simple enough to survive that.

## References
13. Use the brand's scraped images. Attach 3 to 8 of them when available; every range in the prompt names the image it draws on.
14. Every product shot uses a real product image: "the exact product from @ImageN, unchanged".
15. The logo appears only from the official logo image: "the logo from @ImageN, unchanged". Never describe a logo in words.
16. Use a brand style image as a reference only when its look is part of the concept.
17. Never use a reference showing a real, recognisable person.

## People
18. People stay anonymous: back, silhouette, crop or out of focus.
19. Describe a recurring person the same way every time.
20. Hands only for simple actions.

## Sound
21. Sound is generated with the picture. Write it into every range.
22. Name concrete sounds, not moods.
23. Say "No music" when the sound design carries the film. Otherwise name the genre, tempo and 2 instruments, and where the music enters and stops.
24. Dialogue only when the concept needs it, in double quotes, max 8 words.
25. No lyrics.

## Text
26. On-screen text in double quotes, max 6 words, max 3 moments in 15 seconds.
27. Text says something only this brand could say. Otherwise, no text.
28. If the brand has a famous line, use that line.

## Taste
29. Every visual decision has a job. Grain, monochrome, hard shadow, texture and asymmetry have no value on their own.
30. One provocation per film, on purpose.
31. One tension axis, held across the film.
32. Never take subject matter from the taste guide. Subjects come from the brand.
33. Never use: stunning, beautiful, epic, breathtaking, cinematic (on its own), ultra-realistic, hyper-detailed, 4K, 8K, masterpiece, vibrant, dynamic, sleek, futuristic, high quality, award-winning, perfect, magical.
34. Avoid what the model does by default: a red accent unless the brand uses red, slow floating camera, glossy lighting, centred hero with lens flare.
35. If the film would still work with a competitor's logo, it fails.
