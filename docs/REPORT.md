# Gesture Access Control with PYNQ-Z2: project report

**Date:** 13 December 2026

**Authors:** 
- Mikail Vidal
- Carlos Heras Pardo

## Contents

- [1. Introduction and objectives](#1-introduction-and-objectives)
- [2. State of the art](#2-state-of-the-art)
- [3. Methodology](#3-methodology)
  - [3.1 How we worked](#31-how-we-worked)
  - [3.2 Challenges and how we solved them](#32-challenges-and-how-we-solved-them)
- [4. System design](#4-system-design)
  - [4.1 Architecture](#41-architecture)
  - [4.2 Counting fingers](#42-counting-fingers)
  - [4.3 Controller](#43-controller)
  - [4.4 Locks and MQTT topics](#44-locks-and-mqtt-topics)
- [5. Results](#5-results)
  - [5.1 Does the system work as planned?](#51-does-the-system-work-as-planned)
  - [5.2 How good is the finger counter?](#52-how-good-is-the-finger-counter)
  - [5.3 What happens if the light changes?](#53-what-happens-if-the-light-changes)
  - [5.4 Complete system on the board](#54-complete-system-on-the-board)
- [6. Critical analysis](#6-critical-analysis)
- [7. Conclusions](#7-conclusions)
- [References](#references)

## 1. Introduction and objectives

This project implements gesture access control with a PYNQ-Z2 board. The board counts the fingers being held up in a camera image, sends the code to the lock over MQTT and shows the result on a display and with a buzzer.

A keypad has to be touched by everyone who wants to enter. We wanted to find out if a camera and a few hand gestures could replace it. This needs no contact, which is more hygienic, and there are no keys that wear out.

We decided to simulate the locks, because we wanted to concentrate on the gestures and the communication. Each lock still behaves like an independent device with its own state and code, so a real lock could replace it later.

| Objective of the project guide | How we cover it |
| --- | --- |
| a) Two sensors/actuators | Grove OLED display and Grove buzzer |
| b) Switches | SW0 for admin mode, SW1 for lockdown of all locks |
| c) Libraries, OpenCV mandatory | OpenCV and NumPy to count fingers, paho-mqtt for MQTT, Matplotlib for the graphs |
| d) Central notebook | `Notebook_Gesture_Access_Control_Vidal_Heras.ipynb`, from setup to data analysis |
| e) Data collection, analysis and modelling | Log of all MQTT messages, test with 49 labelled photos, logistic regression |
| f) Remote interaction | Locks can be monitored and controlled from a phone over MQTT |

*Table 1. Course objectives and how we cover them.*

## 2. State of the art

**Gesture recognition.** Oudah et al. describe seven groups of camera-based methods, from skin color to deep learning [1]. One example of deep learning is the Hand Landmarker of MediaPipe, which finds 21 points of a hand in an image [2]. This was also our first choice, but it did not work on the board (Section 3.2).

Finding the hand by its skin color is much simpler. The known weakness of this method is changing light [1], and we ran into this problem as well. Our finger counter is based on the idea of Chen et al. [3]: find the center of the palm with the distance transform, separate the palm from the fingers and count the fingers. They work with a circle of 1.2 palm radii, we use 1.7. Because of the changing light, we also measure the limit for the skin color again at every start.

**MQTT.** MQTT is a lightweight protocol that is often used for IoT devices [4]. Devices do not talk to each other directly. They publish messages to topics on a central broker, and other devices subscribe to these topics. We use Mosquitto as the broker. Our broker accepts every device without a password, and we discuss this in Section 6.

## 3. Methodology

### 3.1 How we worked

We built the system in small steps and tested each one before starting the next. We started with the locks and their connection to MQTT, because they don't need any hardware. Then we developed the finger counter on a laptop and wrote the controller that connects both parts. Only after that we moved everything to the PYNQ-Z2 with the real display, buzzer, switches and USB camera. Working on a laptop first made it easier to see whether an error came from the code or from the hardware.

Three decisions shaped the design. First, we wanted the locks to behave like real devices. That is why the lock checks the code itself, and the controller only sends it and waits for the answer. Second, we put the broker on the laptop instead of the board, so the messages cross a real network and we can show them in the demonstration. Third, we save all MQTT messages unprocessed. This way, we could change the analysis later without repeating the tests.

We tested the system in three ways. A script plays finger counts to the controller, and we check how the locks react (Section 5.1). For the finger counter, we took 49 photos of one hand and noted how many fingers it really shows (Section 5.2). At the end, we entered codes on the board while the logger recorded everything (Section 5.4).

### 3.2 Challenges and how we solved them

**MediaPipe did not run on the board.** We first wanted to recognise the hand with MediaPipe, and on the laptop it worked perfectly fine. When we wanted to use it on the PYNQ-Z2, we realised that it is not available for the 32-bit processor of the board. We had to decide between running the recognition on the laptop and finding a simpler method. Since the board should do the work itself, we chose the second option and wrote our own finger counter with OpenCV. It is less powerful than MediaPipe, but it runs on the board and we can explain every step of it.

**A library conflicted with the board.** Our first version of the locks used the library Pydantic to check the data. On the board we noticed that PYNQ needs an older version of the same library. Installing the new version could have broken PYNQ's own software, so we rewrote the lock as a normal Python class. We concluded that on a board with fixed software, fewer libraries are the safer choice.

**The other camera saw other colors.** The finger counter worked with the camera of the laptop, but struggled with the USB camera on the board. We lowered the cut-off for skin from 140 to 135, it worked again, and we thought the problem was solved. Later it failed completely in front of an orange door, whatever cut-off we tried. This showed us that we had only treated the symptom, and that the color measure itself was the problem. Instead of adjusting more values by hand, we took the 49 photos and compared two color measures on them. Based on the result, we replaced the old one (Section 5.2).

**The automatic cut-off was too high.** With the new color measure, the program calculated a cut-off of 218 on the board and did not recognise the hand at all. In a second try it was 205 and worked only partly. We assumed that the camera needs a moment to adjust its colors and that small red spots in the background raise the value. That is why the program now ignores the first 30 frames and the reddest 1% of the pixels. After this change, the test on the board worked.

## 4. System design

### 4.1 Architecture

The board runs the finger counter, the controller, the logger and the four simulated locks. The broker runs on a laptop (Figure 1). Locks and controller only communicate through the broker, even though they run on the same board. We chose this on purpose, so that a real lock could replace a simulated one without changing the controller.

![Figure 1. System architecture](figures/architecture.png)

*Figure 1. System architecture.*

| Device | Connection | Use |
| --- | --- | --- |
| USB camera | USB host port | Sees the hand |
| Grove OLED 128×64 | I2C | Shows instructions, entered digits as `*` and the result |
| Grove buzzer | D2 | Different sounds for digit, success, error and alarm |
| SW0, SW1 | On board | Admin mode, lockdown |
| BTN3 | On board | Stops the program |

*Table 2. Hardware.*

### 4.2 Counting fingers

The hand is shown inside a fixed box in the image. For every frame we do three steps:

1. **Find the skin.** For each pixel we calculate the share of red, R / (R + G), on a scale from 0 to 255. Skin has a high share of red. A pixel counts as skin if its value is above a cut-off. At the start, the program measures the empty box for 30 frames and sets the cut-off slightly above the value that 99% of its pixels stay below.
2. **Find the palm.** The largest connected area is the hand. The distance transform [3] gives every point of the hand its distance to the edge. The point with the largest distance is the centre of the palm, and this distance is the palm radius.
3. **Count the fingers.** We remove a circle of 1.7 palm radii around the centre. Every piece that is left is a finger. Very small pieces and the wrist are ignored.

A single frame can be wrong, for example while the hand is still opening. That is why a digit only counts if at least 80% of the frames within about one second agree. We call this share the confidence. To enter the same digit twice, the hand has to be lowered in between.

### 4.3 Controller

The controller has to know at any time whether it waits for a lock number, a digit or an answer. We therefore built it as a state machine: it is always in exactly one state, and certain events move it to the next one (Figure 2). For example, it goes from "Code" to "Check" after four digits and then waits for the answer of the lock.

![Figure 2. Controller states](figures/controller_states.png)

*Figure 2. States of the controller.*

### 4.4 Locks and MQTT topics

A correct code opens a lock for 5 seconds. Three wrong codes block it for 60 seconds and send an alert. If a lock loses its connection, the broker announces it as offline. MQTT calls this message the last will.

| Topic (after `gestureaccess/`) | From -> to | Content |
| --- | --- | --- |
| `locks/<lock>/cmd` | Controller or phone -> lock | `code 1234`, `unlock`, `lock`, `lockdown on`, `set_code 1234` |
| `locks/all/cmd` | Controller or phone -> all locks | The same commands |
| `locks/<lock>/state` | Lock -> all | State, failed attempts, end of the block |
| `locks/<lock>/event` | Lock -> all | Access granted or denied, lock blocked |
| `controller/status` | Controller -> all | State, result, duration, confidence |
| `alerts` | Lock -> phone | Lock blocked after three wrong codes |

*Table 3. MQTT topics.*

## 5. Results

### 5.1 Does the system work as planned?

Yes, all planned situations gave the expected result (Table 4). These tests ran on a laptop with a real broker, but with scripted finger counts and without the real display, buzzer and switches.

| Situation | Result |
| --- | --- |
| Correct code, 10% of the frames wrong | Lock opens |
| Three wrong codes | Lock blocked for 60 s, alarm and alert |
| Lock number that does not exist | Error sound |
| No hand for 10 s | Back to the start |
| New code in admin mode | Code changed |
| New code confirmed incorrectly | Code not changed |
| SW1 on and off | All locks enter and leave lockdown |
| Lock offline | "No response" after 3 s |

*Table 4. Functional tests.*

We also tested what happens if single frames are read incorrectly. For this, a script sent finger counts to the controller in which up to 30% of the frames were randomly wrong. The controller still accepted the correct digit every time. It only needed longer, 1.6 s instead of 1.0 s, because it waits until 80% of the frames agree.

### 5.2 How good is the finger counter?

It counted 45 of the 49 photos correctly, which is **92%**. With so few photos this number is uncertain: the 95% confidence interval (Wilson method) goes from 81% to 97%. Figure 3 shows which numbers were confused.

![Figure 3. Confusion matrix](figures/confusion_matrix.png)

*Figure 3. Shown and counted fingers. Correct photos are on the diagonal.*

Figure 4 shows the four mistakes. The hand was found correctly each time, so the color was not the problem. The position of the hand was:

- **Pictures 1 and 2:** the circle is on the forearm or the wrist instead of the palm.
- **Picture 3:** two fingers are so close together that they count as one.
- **Picture 4:** the thumb hardly sticks out of the circle.

![Figure 4. The four mistakes](figures/misreads.png)

*Figure 4. The four mistakes. White is the detected hand, orange is the circle that is removed.*

**Choice of the color measure.** Our first version used the Cr channel, which describes how red a pixel is. After it had failed in front of the orange door (Section 3.2), we compared it with the share of red. To make the comparison fair, we used the same photos and gave each measure its best cut-off (Figure 5). The share of red reaches 96%, Cr only 24%, so the decision was clear. The reason is that Cr also depends on brightness: a bright orange door gets a similar value as a hand in the shade. The share of red compares two colors of the same pixel, so the brightness largely cancels out.

![Figure 5. Comparison of the color measures](figures/colour_measures.png)

*Figure 5. Best accuracy of both color measures on the 49 photos.*

### 5.3 What happens if the light changes?

After our experience with the two cameras, we wanted to know how much the light matters. All our photos were taken in the same light, so we changed the brightness and the amount of red in the photos with the computer. The blue bars in Figure 6 use the cut-off from the start, as our system does. The orange bars use the best cut-off for the new light.

![Figure 6. Changes in light](figures/light_changes.png)

*Figure 6. Accuracy after simulated changes in light.*

Half the brightness is no big problem, but 20% more red light lowers the accuracy to 55%. With a new cut-off it would be 96%. **So the counting still works, only the cut-off from the start no longer fits.**

**Model.** We also wanted to predict when the finger counter can be trusted. Four mistakes in 49 photos are too few to learn from, so we used the photos with changed light. We chose a logistic regression, because it predicts the probability of a yes/no result and is easy to explain. Here it predicts from the change in brightness and red light whether the finger count is correct. The training data are 980 simulated cases, 20 random light changes for each photo.

We tested the model with 7-fold cross-validation: it is trained on six sevenths of the photos and tested on the rest, until every photo was tested once. Half of the cases are correct, so guessing would be right 50% of the time.

| Model | Correct predictions | AUC |
| --- | --- | --- |
| Brightness and red only | 60% | 0.63 |
| Also with their squares and product | 82% | 0.89 |

*Table 5. Comparison of the models. An AUC of 0.5 is guessing, 1 is perfect.*

We started with the simple model and were not satisfied with it. It can only learn "more is better" or "less is better". In reality, both too much and too little red are bad, and adding the squares makes this possible. We added the product because the changes influence each other: darker and redder light partly cancel out.

![Figure 7. Model](figures/recognition_model.png)

*Figure 7. Prediction of the model (line) and measured accuracy (dots) if only one thing changes.*

Figure 7 shows that the model follows the trend, but is too smooth. With 20% more red it predicts 78%, while we measured 55%. It is still useful to see the safe range: between 0.8 and 1.1 times the red light of the start, at least 88% of the counts were correct.

### 5.4 Complete system on the board

For the last test, the notebook ran on the PYNQ-Z2 with the USB camera, the display and the buzzer, and the broker ran on the laptop. We entered 17 codes. 5 of them were meant to fail: four wrong codes and one attempt on a blocked lock. Three more failed because we showed a wrong code or chose the wrong lock by mistake.

| Lock | Attempts | Granted | Wrong code | Blocked |
| --- | --- | --- | --- | --- |
| `lab` | 4 | 3 | 1 | 0 |
| `classroom` | 4 | 2 | 2 | 0 |
| `cafeteria` | 7 | 3 | 3 | 1 |
| `main_hall` | 2 | 1 | 1 | 0 |
| **Total** | **17** | **9** | **7** | **1** |

*Table 6. Access attempts on the board.*

The camera read all 17 entries as we showed them. The locks also reacted correctly every time. Figure 8 shows the test over time: after the third wrong code, `cafeteria` was blocked for one minute and rejected the next attempt.

![Figure 8. Attempts over time](figures/attempts.png)

*Figure 8. Attempts on the board. The grey area is the time in which the lock was blocked.*

Entering a code took about 14 s (median), including the choice of the lock. The lock itself answered in about 0.1 s, so almost all of this time is needed to show the digits.

## 6. Critical analysis

Our system works from the gesture to the lock, but we would not use it for a real door yet.

**Security.** The biggest problem is the open broker. Anyone in the network can send `unlock` and does not need a code at all, and the codes are sent without encryption. We accepted this for a demonstration in our own network, but a real system needs passwords, permissions for each topic and encryption (TLS). The gestures themselves are also weaker than a keypad. With digits from 0 to 5 there are only 6⁴ = 1,296 codes instead of 10,000. Because of the block after three wrong codes, trying all of them still takes about 7 hours, but the same block also lets anyone lock out other people on purpose. Finally, gestures are easy to watch from a distance.

**Finger counter.** The light remains the main weakness, because the cut-off is only measured once at the start. Our 80% rule removes random mistakes, but it cannot help if the hand is held badly, since the mistake is then in every frame. With 92% accuracy per digit, only about 65% of the entries with five digits would be without a mistake. On the board it went better, because we saw the camera image and could correct the hand. We also have to be careful with this number: we only tested one hand in one place, and other skin tones or backgrounds can give other results.

**Test on the board.** 17 attempts are enough to show that the system works, but not to calculate a reliable error rate. We also did not write down the shown digits during the test, so the log alone cannot prove that each one was read correctly. Next time we would note them. The test also showed us two things we would change in the controller: it should update the display before playing the sound, so the result appears faster, and it should say that a lock is blocked right after the selection, not only after all four digits.

## 7. Conclusions

We wanted to find out if hand gestures can replace a keypad. Our system opens simulated locks over MQTT, all functions worked in our tests and on the board, and the finger counter was correct in 92% of the photos. For a demonstration this is enough. For a real door, the security and the robustness against changing light would have to be better.

We learned the most from the things that did not work. Losing MediaPipe forced us to understand how a hand can be recognised step by step. The orange door taught us that changing a value until it works is not a solution. Only when we compared both color measures on the same photos, we could decide based on data. We would also test on the board much earlier, because most of our problems only appeared there.

If we continued the project, we would first protect the broker with passwords and encryption. Then we would measure the cut-off again whenever no hand is in the box, and look for the palm only in the upper part of the hand, so it is not confused with the forearm. The last step would be to connect a real lock.

## References

[1] M. Oudah, A. Al-Naji and J. Chahl, "Hand gesture recognition based on computer vision: a review of techniques", *Journal of Imaging*, vol. 6, no. 8, art. 73, 2020. [pmc.ncbi.nlm.nih.gov/articles/PMC8321080](https://pmc.ncbi.nlm.nih.gov/articles/PMC8321080/)

[2] Google AI Edge, "Hand Landmarker", MediaPipe documentation, updated 3 December 2026. [developers.google.com/edge/mediapipe](https://developers.google.com/edge/mediapipe/solutions/vision/hand_landmarker)

[3] Z. Chen, J.-T. Kim, J. Liang, J. Zhang and Y.-B. Yuan, "Real-time hand gesture recognition using finger segmentation", *The Scientific World Journal*, vol. 2014, art. 267872, 2014. [pmc.ncbi.nlm.nih.gov/articles/PMC4099175](https://pmc.ncbi.nlm.nih.gov/articles/PMC4099175/)

[4] Eclipse Mosquitto, "MQTT man page". [mosquitto.org/man/mqtt-7.html](https://mosquitto.org/man/mqtt-7.html)
